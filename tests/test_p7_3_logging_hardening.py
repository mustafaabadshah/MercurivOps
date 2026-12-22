"""P7.3 logging-hardening regressions: transport redaction and vendor error handling.

All identifiers and credentials in this module are synthetic fixtures and all HTTP
traffic is served by in-memory ``httpx.MockTransport`` handlers.
"""
from __future__ import annotations

import io
import json
import logging
import time
import traceback

import httpx
import pytest

from foundation import app as foundation_app
from foundation.v3 import ci_investigation, workflow_integration
from foundation.v3.composio_adapter import (
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    _redact_and_bound_payload,
    composio_user_id,
    register_approved_fixture_transport,
    sanitize_vendor_error,
)
from foundation.v3.credential_http import (
    _HTTP_LOGGER_NAMES,
    _ProtectedTransportFilter,
    _SanitizeTransportFilter,
    configure_http_log_protection,
    credential_http,
    redact_connected_account_refs,
    sanitize_http_text,
)
from foundation.v3.github_engineering import redact_ci_logs
from foundation.v3.managed_observability import ManagedExecutionMetrics

ACCOUNT = "ca_synthetic_log_hardening_001"
PENDING_ACCOUNT = "ca_synthetic_log_hardening_002"
API_KEY = "synthetic-composio-api-key-001"
SECRET_TOKEN = "ghp_1234567890abcdefghijklmnopqrstuvwx"
QUERY_SECRET = "synthetic-query-secret"
SAFE_RUN_ID = 9007199254741001


def _captured_log_text(caplog) -> str:
    parts: list[str] = []
    for record in caplog.records:
        parts.append(record.getMessage())
        if record.exc_text:
            parts.append(record.exc_text)
    return "\n".join(parts)


def _assert_no_sensitive_markers(text: str, *, markers: tuple[str, ...]) -> None:
    for marker in markers:
        assert marker not in text, f"sensitive marker leaked into logs: {marker!r}"


def test_httpx_request_logging_redacts_connected_account_urls(caplog):
    caplog.set_level(logging.DEBUG)
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json={"ok": True})

    url = (
        f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}/revoke"
        f"?api_key={QUERY_SECRET}"
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        resp = client.get(url)
    assert resp.status_code == 200
    # The transport still receives the real URL; only the log record is sanitized.
    assert seen_urls == [url]

    logging.getLogger("httpx").debug(
        "client-debug url=%s headers=%s",
        url,
        f"x-api-key: {API_KEY}, Authorization: Bearer {SECRET_TOKEN}",
    )

    text = _captured_log_text(caplog)
    assert "HTTP Request: GET https://backend.composio.dev/[REDACTED]" in text
    assert "200 OK" in text
    assert "client-debug url=https://backend.composio.dev/[REDACTED]" in text
    _assert_no_sensitive_markers(
        text,
        markers=(
            ACCOUNT,
            QUERY_SECRET,
            API_KEY,
            SECRET_TOKEN,
            "/connected_accounts/",
            "/api/v3",
            "x-api-key",
            "Authorization",
        ),
    )


def test_httpcore_logging_redacts_urls_headers_and_exceptions(caplog):
    caplog.set_level(logging.DEBUG)
    url = f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"

    logging.getLogger("httpcore.connection").debug(
        "connect_tcp.started host=backend.composio.dev port=443"
    )
    logging.getLogger("httpcore.http11").debug(
        "send_request_headers.started request=<Request [b'GET']> url=%s headers=(%s)",
        url,
        f"(b'x-api-key', b'{API_KEY}')",
    )
    logging.getLogger("httpcore.http11").debug(
        "send_request_headers.started request=<Request [b'GET']> Authorization: Bearer %s",
        SECRET_TOKEN,
    )
    for name in ("httpcore", "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
        logging.getLogger(name).debug("transport-trace url=%s account=%s", url, ACCOUNT)
    try:
        raise httpx.ConnectError(f"connect failed for {url} account={ACCOUNT}")
    except httpx.ConnectError:
        logging.getLogger("httpcore.http11").exception("send_request_headers.failed")

    text = _captured_log_text(caplog)
    assert "connect_tcp.started host=backend.composio.dev port=443" in text
    assert "send_request_headers.started request=<Request [b'GET']>" in text
    assert "send_request_headers.failed" in text
    assert "ConnectError" in text
    assert "https://backend.composio.dev/[REDACTED]" in text
    _assert_no_sensitive_markers(
        text,
        markers=(
            ACCOUNT,
            QUERY_SECRET,
            API_KEY,
            SECRET_TOKEN,
            "/connected_accounts/",
            "/api/v3",
            "x-api-key",
            "Authorization",
        ),
    )

    failed_records = [
        record for record in caplog.records if record.getMessage().startswith("send_request_headers.failed")
    ]
    assert failed_records
    failed = failed_records[-1]
    assert failed.exc_info is None
    assert failed.exc_text and "ConnectError" in failed.exc_text
    assert ACCOUNT not in failed.exc_text and "/connected_accounts/" not in failed.exc_text


def test_production_logging_configuration_applies_explicit_http_protection(caplog):
    caplog.set_level(logging.DEBUG)
    assert hasattr(foundation_app, "configure_http_log_protection")

    configure_http_log_protection()
    configure_http_log_protection()
    for name in _HTTP_LOGGER_NAMES:
        filters = logging.getLogger(name).filters
        assert sum(isinstance(item, _ProtectedTransportFilter) for item in filters) == 1
        assert sum(isinstance(item, _SanitizeTransportFilter) for item in filters) == 1

    httpx_logger = logging.getLogger("httpx")
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s:%(message)s"))
    # Simulate a logger that has not yet been configured; configure must restore protection.
    httpx_logger.filters.clear()
    configure_http_log_protection()
    httpx_logger.addHandler(handler)
    try:
        url = (
            f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}/revoke"
            f"?api_key={QUERY_SECRET}"
        )
        httpx_logger.info('HTTP Request: GET %s "HTTP/1.1 200 OK"', url)
        httpx_logger.debug("unrelated-context-visible")
        logging.getLogger("foundation.test_diagnostic").info("application-diagnostic-visible")
    finally:
        httpx_logger.removeHandler(handler)

    stream_text = stream.getvalue()
    assert "INFO:httpx:HTTP Request: GET https://backend.composio.dev/[REDACTED]" in stream_text
    assert "unrelated-context-visible" in stream_text
    assert "application-diagnostic-visible" in caplog.text
    combined = stream_text + "\n" + _captured_log_text(caplog)
    _assert_no_sensitive_markers(
        combined,
        markers=(ACCOUNT, QUERY_SECRET, "/connected_accounts/", "/api/v3", "api_key="),
    )


def test_credential_http_context_suppression_and_global_redaction(caplog):
    caplog.set_level(logging.DEBUG)
    url = f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"

    with credential_http():
        logging.getLogger("httpx").info('HTTP Request: GET %s "HTTP/1.1 200 OK"', url)
        logging.getLogger("httpcore.http11").debug("protected-transport url=%s", url)
        try:
            raise httpx.ConnectError(f"protected-exception {url}")
        except httpx.ConnectError:
            logging.getLogger("httpcore.connection").exception("protected-exception-log")

    assert "protected" not in _captured_log_text(caplog)
    assert not caplog.records

    logging.getLogger("httpx").info("after-context url=%s", url)
    text = _captured_log_text(caplog)
    assert "after-context url=https://backend.composio.dev/[REDACTED]" in text
    _assert_no_sensitive_markers(
        text,
        markers=(ACCOUNT, QUERY_SECRET, "/connected_accounts/", "/api/v3", "api_key="),
    )


def _adapter_handler(seen_requests: list[httpx.Request], *, mode: str):
    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        path = request.url.path
        if request.method == "GET" and path.endswith(f"/connected_accounts/{ACCOUNT}"):
            return httpx.Response(
                200,
                json={
                    "connected_account_id": ACCOUNT,
                    "user_id": composio_user_id("ws-hardening", "user-hardening"),
                    "toolkit": "github",
                    "status": "ACTIVE",
                    "external_account_id": "gh_hardening_001",
                    "display_name": "hardening-fixture",
                },
            )
        if request.method == "POST" and path.endswith("/tool_router/session"):
            return httpx.Response(
                200,
                json={"session_id": "csess_hardening_001", "expires_at": time.time() + 120},
            )
        if request.method == "POST" and (
            ("/tool_router/session/" in path and path.endswith("/execute"))
            or "/tools/execute/" in path
        ):
            body = json.loads(request.read().decode("utf-8"))
            slug = str(body.get("tool_slug") or path.rsplit("/", 1)[-1])
            if slug == "GITHUB_GET_A_REPOSITORY":
                return httpx.Response(
                    200, json={"data": {"id": 31, "full_name": "fixture/repository"}}
                )
            if slug == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY":
                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "workflow_runs": [
                                {
                                    "id": SAFE_RUN_ID,
                                    "name": f"CI for {ACCOUNT}",
                                    "head_sha": "a" * 40,
                                    "conclusion": "failure",
                                    f"key_{ACCOUNT}": ACCOUNT,
                                }
                            ],
                            "requested_by": ACCOUNT,
                            "run_id": SAFE_RUN_ID - 1,
                        }
                    },
                )
        return httpx.Response(404, json={"detail": f"unexpected {mode} path"})

    return handler


@pytest.mark.parametrize("mode", ["session", "direct"])
def test_composio_adapter_requests_and_responses_do_not_log_account_reference(mode, caplog):
    caplog.set_level(logging.DEBUG)
    seen_requests: list[httpx.Request] = []
    adapter = ComposioSessionAdapter(
        api_key=API_KEY,
        base_url="https://vendor.invalid/api/v3",
        transport=register_approved_fixture_transport(
            httpx.MockTransport(_adapter_handler(seen_requests, mode=mode))
        ),
        execution_mode=mode,
        cache_sessions=False,
        state_epoch_fn=lambda _ws, _acc: "epoch-hardening-001",
    )
    result = adapter.execute_governed_tool(
        workspace_id="ws-hardening",
        user_id="user-hardening",
        connected_account_id=ACCOUNT,
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={"owner": "fixture", "repo": "repository", "per_page": 3},
        authorized_repository_full_name="fixture/repository",
        expected_repository_id=31,
    )

    # Real requests reached the injected transport with the real header and account paths.
    assert seen_requests
    assert all(request.headers.get("x-api-key") == API_KEY for request in seen_requests)
    paths = [(request.method, request.url.path) for request in seen_requests]
    assert any(path.endswith(f"/connected_accounts/{ACCOUNT}") for _, path in paths)
    if mode == "session":
        assert any(
            "/tool_router/session/" in path and path.endswith("/execute") for _, path in paths
        )
        assert not any("/tools/execute/" in path for _, path in paths)
        assert result["session_id"] == "csess_hardening_001"
    else:
        assert any("/tools/execute/" in path for _, path in paths)
        assert not any("/tool_router/session" in path for _, path in paths)
        assert "session_id" not in result

    assert result["tool"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    assert result["repository"] == "fixture/repository"
    assert result["repository_id"] == 31
    assert result["execution_mode"] == mode
    assert result["untrusted_content"] is True
    assert result["truncated"] is False
    assert result["redacted_secrets"] >= 2
    serialized_data = json.dumps(result["data"], sort_keys=True)
    assert ACCOUNT not in serialized_data
    assert "/connected_accounts/" not in serialized_data
    assert "[REDACTED]" in serialized_data
    assert str(SAFE_RUN_ID) in serialized_data
    assert str(SAFE_RUN_ID - 1) in serialized_data

    log_text = _captured_log_text(caplog)
    _assert_no_sensitive_markers(
        log_text,
        markers=(ACCOUNT, API_KEY, "/connected_accounts/", "/api/v3", "vendor.invalid/api/v3"),
    )


def test_composio_connect_link_and_disconnect_requests_do_not_log_account_reference(caplog):
    caplog.set_level(logging.DEBUG)
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        path = request.url.path
        if request.method == "POST" and path.endswith("/connected_accounts/link"):
            return httpx.Response(
                200,
                json={
                    "connected_account_id": PENDING_ACCOUNT,
                    "redirect_url": (
                        f"https://backend.composio.dev/connect/{PENDING_ACCOUNT}?state=synthetic"
                    ),
                },
            )
        if request.method == "POST" and path.endswith(f"/connected_accounts/{ACCOUNT}/revoke"):
            return httpx.Response(200, json={"status": "REVOKED", "connected_account_id": ACCOUNT})
        if request.method == "DELETE" and path.endswith(f"/connected_accounts/{ACCOUNT}"):
            return httpx.Response(204)
        return httpx.Response(404, json={"detail": f"unexpected {path}"})

    adapter = ComposioSessionAdapter(
        api_key=API_KEY,
        base_url="https://vendor.invalid/api/v3",
        transport=register_approved_fixture_transport(httpx.MockTransport(handler)),
        execution_mode="session",
        cache_sessions=False,
    )
    link = adapter.create_connect_link(
        workspace_id="ws-hardening",
        user_id="user-hardening",
        callback_url="https://app.example.test/callback",
    )
    assert link["pending_account_id"] == PENDING_ACCOUNT
    disconnect = adapter.disconnect_account(
        workspace_id="ws-hardening",
        user_id="user-hardening",
        connected_account_id=ACCOUNT,
    )
    assert disconnect == {"upstream_revoked": True, "status": "revoked"}
    assert len(seen_requests) == 3
    assert all(request.headers.get("x-api-key") == API_KEY for request in seen_requests)

    log_text = _captured_log_text(caplog)
    _assert_no_sensitive_markers(
        log_text,
        markers=(
            ACCOUNT,
            PENDING_ACCOUNT,
            API_KEY,
            "/connected_accounts/",
            "/api/v3",
            "backend.composio.dev/connect",
        ),
    )


def test_composio_transport_exception_and_vendor_errors_redact_connected_account(caplog):
    caplog.set_level(logging.DEBUG)
    metrics = ManagedExecutionMetrics()
    alerts: list[dict] = []
    metrics.add_alert_sink(alerts.append)

    def raising_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            f"upstream failed for {request.url} account={ACCOUNT}", request=request
        )

    adapter = ComposioSessionAdapter(
        api_key=API_KEY,
        base_url="https://vendor.invalid/api/v3",
        transport=register_approved_fixture_transport(httpx.MockTransport(raising_handler)),
        execution_mode="session",
        metrics=metrics,
    )
    with pytest.raises(ComposioUnavailable) as exc_info:
        adapter.verify_connected_account(
            workspace_id="ws-hardening",
            user_id="user-hardening",
            connected_account_id=ACCOUNT,
        )
    exc = exc_info.value
    formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    assert exc.__cause__ is None
    assert "https://vendor.invalid/[REDACTED]" in str(exc)
    for text in (str(exc), repr(exc), formatted, _captured_log_text(caplog)):
        _assert_no_sensitive_markers(
            text,
            markers=(ACCOUNT, API_KEY, "/connected_accounts/", "/api/v3"),
        )

    caplog.clear()

    def unavailable_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": f"vendor unavailable for {ACCOUNT}"})

    unavailable_adapter = ComposioSessionAdapter(
        api_key=API_KEY,
        base_url="https://vendor.invalid/api/v3",
        transport=register_approved_fixture_transport(httpx.MockTransport(unavailable_handler)),
        execution_mode="session",
        metrics=metrics,
    )
    with pytest.raises(ComposioUnavailable) as unavailable_info:
        unavailable_adapter.verify_connected_account(
            workspace_id="ws-hardening",
            user_id="user-hardening",
            connected_account_id=ACCOUNT,
        )
    assert str(unavailable_info.value) == "Managed integration provider is unavailable."
    assert alerts[-1]["code"] == "managed_vendor_unavailable"
    assert alerts[-1]["detail"] == "vendor_status=503"
    combined = (
        str(unavailable_info.value)
        + "\n"
        + json.dumps(alerts)
        + "\n"
        + _captured_log_text(caplog)
    )
    _assert_no_sensitive_markers(combined, markers=(ACCOUNT, API_KEY, "/connected_accounts/"))

    caplog.clear()

    def rejected_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400, json={"detail": f"ToolNotInEnabledList {ACCOUNT}", "code": 4310}
        )

    rejected_adapter = ComposioSessionAdapter(
        api_key=API_KEY,
        base_url="https://vendor.invalid/api/v3",
        transport=register_approved_fixture_transport(httpx.MockTransport(rejected_handler)),
        execution_mode="session",
        metrics=metrics,
    )
    with pytest.raises(ComposioDenied) as denied_info:
        rejected_adapter.verify_connected_account(
            workspace_id="ws-hardening",
            user_id="user-hardening",
            connected_account_id=ACCOUNT,
        )
    assert str(denied_info.value) == (
        "Managed integration provider rejected the request (HTTP 400)."
    )
    assert alerts[-1]["code"] == "managed_vendor_tool_allowlist_rejection"
    assert alerts[-1]["detail"] == "vendor_status=400"
    combined = (
        str(denied_info.value)
        + "\n"
        + json.dumps(alerts)
        + "\n"
        + _captured_log_text(caplog)
    )
    _assert_no_sensitive_markers(combined, markers=(ACCOUNT, API_KEY, "/connected_accounts/"))


def test_vendor_error_redaction_and_safe_identifiers_preserved():
    text, count, truncated = redact_ci_logs(
        f"account={ACCOUNT} path=/connected_accounts/{ACCOUNT}/revoke "
        f"run_id={SAFE_RUN_ID} repository=fixture/repository",
        max_bytes=16384,
    )
    assert count >= 2
    assert truncated is False
    assert ACCOUNT not in text
    assert "[REDACTED]" in text
    assert f"run_id={SAFE_RUN_ID}" in text
    assert "repository=fixture/repository" in text

    synthetic_secrets = (
        "ghp_1234567890abcdefghijklmnopqrstuvwx",
        "github_pat_11AAAAAA00000000000000_secretTokenValue999",
        "sk-syntheticsecret12345",
        "Bearer syntheticbearertoken123456",
        "api_key='synthetic-api-key'",
        'token="synthetic-token-value"',
    )
    for secret in synthetic_secrets:
        cleaned, redacted_count, was_truncated = redact_ci_logs(
            f"diagnostic {secret} end", max_bytes=16384
        )
        assert redacted_count >= 1
        assert was_truncated is False
        assert secret not in cleaned
        assert "[REDACTED]" in cleaned

    safe = (
        "ca_fingerprint=deadbeef ca_bundle=/tmp/ca.pem ca_cert=abc "
        f"run_id={SAFE_RUN_ID} repository=fixture/repository status=503 "
        "tool=GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    )
    cleaned_safe, safe_count, safe_truncated = redact_ci_logs(safe, max_bytes=16384)
    assert cleaned_safe == safe
    assert safe_count == 0
    assert safe_truncated is False

    for safe_name in ("ca_cert", "ca_bundle", "ca_fingerprint", "ca_sha256"):
        cleaned_ref, ref_count = redact_connected_account_refs(f"{safe_name}=value")
        assert cleaned_ref == f"{safe_name}=value"
        assert ref_count == 0
    redacted_ref, ref_count = redact_connected_account_refs(f"account {ACCOUNT}")
    assert redacted_ref == "account [REDACTED]"
    assert ref_count == 1
    long_ref = "ca_" + "a" * 200
    cleaned_long, long_count = redact_connected_account_refs(f"key_{long_ref}=1")
    assert cleaned_long == "key_[REDACTED]=1"
    assert long_count == 1

    url = f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"
    request = httpx.Request("GET", url)
    response = httpx.Response(404, request=request)
    try:
        raise httpx.HTTPStatusError(
            f"404 for {url} account={ACCOUNT}", request=request, response=response
        )
    except httpx.HTTPStatusError as error:
        sanitized = sanitize_vendor_error(error)
    assert ACCOUNT not in sanitized
    assert "/connected_accounts/" not in sanitized
    assert "https://backend.composio.dev/[REDACTED]" in sanitized
    assert "404" in sanitized
    assert len(sanitized) <= 300

    sanitized_text = sanitize_http_text(
        f"Authorization: Bearer {SECRET_TOKEN} x-api-key: {API_KEY} url={url}"
    )
    _assert_no_sensitive_markers(
        sanitized_text, markers=(ACCOUNT, QUERY_SECRET, API_KEY, SECRET_TOKEN, "Authorization", "x-api-key")
    )


def test_nested_and_serialized_vendor_structures_are_redacted():
    long_ref = "ca_" + "b" * 200
    nested = {
        ACCOUNT: [f"https://backend.composio.dev/api/v3/connected_accounts/{ACCOUNT}?x=1"],
        "serialized": json.dumps({"account": ACCOUNT, "run_id": SAFE_RUN_ID}),
        "tuple": (f"account={ACCOUNT}", {"safe": "fixture/repository"}),
        "long_ref": f"key_{long_ref}",
        "safe_run_id": SAFE_RUN_ID,
    }
    redacted, count, truncated = _redact_and_bound_payload(nested, max_bytes=16384)
    serialized = json.dumps(redacted, sort_keys=True)
    assert ACCOUNT not in serialized
    assert long_ref not in serialized
    assert "[REDACTED]" in serialized
    assert count >= 3
    assert truncated is False
    assert str(SAFE_RUN_ID) in serialized
    assert "fixture/repository" in serialized

    encoded = json.dumps(
        {"detail": f"account {ACCOUNT}", "safe": {"run_id": SAFE_RUN_ID}}
    )
    redacted_encoded, encoded_count, encoded_truncated = _redact_and_bound_payload(
        {"raw": encoded}, max_bytes=16384
    )
    encoded_out = json.dumps(redacted_encoded)
    assert ACCOUNT not in encoded_out
    assert "[REDACTED]" in encoded_out
    assert str(SAFE_RUN_ID) in encoded_out
    assert encoded_count >= 1
    assert encoded_truncated is False

    detail = {
        ACCOUNT: [f"account {ACCOUNT}"],
        f"key_{ACCOUNT}": {"value": f"/connected_accounts/{ACCOUNT}"},
        "run_id": SAFE_RUN_ID,
        "tool": "GITHUB_GET_A_REPOSITORY",
        "ca_fingerprint": "deadbeef",
    }
    for module in (ci_investigation, workflow_integration):
        clean = module._sanitize_detail(detail)
        blob = json.dumps(clean, sort_keys=True)
        assert ACCOUNT not in blob
        assert "[REDACTED]" in blob
        assert str(SAFE_RUN_ID) in blob
        assert "GITHUB_GET_A_REPOSITORY" in blob
        assert "ca_fingerprint" in blob

    metrics = ManagedExecutionMetrics()
    alerts: list[dict] = []
    metrics.add_alert_sink(alerts.append)
    metrics.emit_alert(
        "managed_vendor_unavailable",
        detail=f"vendor_status=503 account={ACCOUNT}",
        mode="session",
    )
    alert_blob = json.dumps(alerts)
    assert ACCOUNT not in alert_blob
    assert "vendor_status=503" in alerts[0]["detail"]
    assert "[REDACTED]" in alerts[0]["detail"]
