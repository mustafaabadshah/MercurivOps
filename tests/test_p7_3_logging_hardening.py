"""P7.3 logging-hardening regressions: transport redaction and vendor error handling.

All identifiers and credentials in this module are synthetic fixtures and all HTTP
traffic is served by in-memory ``httpx.MockTransport`` handlers.
"""
from __future__ import annotations

import io
import json
import logging

import httpx

from foundation import app as foundation_app
from foundation.v3 import workflow_integration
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

ACCOUNT = "ca_synthetic_log_hardening_001"
API_KEY = "synthetic-connector-api-key-001"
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
        f"https://api.openconnector.dev/api/v3/connected_accounts/{ACCOUNT}/revoke"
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
    assert "HTTP Request: GET https://api.openconnector.dev/[REDACTED]" in text
    assert "200 OK" in text
    assert "client-debug url=https://api.openconnector.dev/[REDACTED]" in text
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
    url = f"https://api.openconnector.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"

    logging.getLogger("httpcore.connection").debug(
        "connect_tcp.started host=api.openconnector.dev port=443"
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
    assert "connect_tcp.started host=api.openconnector.dev port=443" in text
    assert "send_request_headers.started request=<Request [b'GET']>" in text
    assert "send_request_headers.failed" in text
    assert "ConnectError" in text
    assert "https://api.openconnector.dev/[REDACTED]" in text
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
            f"https://api.openconnector.dev/api/v3/connected_accounts/{ACCOUNT}/revoke"
            f"?api_key={QUERY_SECRET}"
        )
        httpx_logger.info('HTTP Request: GET %s "HTTP/1.1 200 OK"', url)
        httpx_logger.debug("unrelated-context-visible")
        logging.getLogger("foundation.test_diagnostic").info("application-diagnostic-visible")
    finally:
        httpx_logger.removeHandler(handler)

    stream_text = stream.getvalue()
    assert "INFO:httpx:HTTP Request: GET https://api.openconnector.dev/[REDACTED]" in stream_text
    assert "unrelated-context-visible" in stream_text
    assert "application-diagnostic-visible" in caplog.text
    combined = stream_text + "\n" + _captured_log_text(caplog)
    _assert_no_sensitive_markers(
        combined,
        markers=(ACCOUNT, QUERY_SECRET, "/connected_accounts/", "/api/v3", "api_key="),
    )


def test_credential_http_context_suppression_and_global_redaction(caplog):
    caplog.set_level(logging.DEBUG)
    url = f"https://api.openconnector.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"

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
    assert "after-context url=https://api.openconnector.dev/[REDACTED]" in text
    _assert_no_sensitive_markers(
        text,
        markers=(ACCOUNT, QUERY_SECRET, "/connected_accounts/", "/api/v3", "api_key="),
    )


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

    url = f"https://api.openconnector.dev/api/v3/connected_accounts/{ACCOUNT}?api_key={QUERY_SECRET}"
    sanitized_text = sanitize_http_text(
        f"Authorization: Bearer {SECRET_TOKEN} x-api-key: {API_KEY} url={url}"
    )
    _assert_no_sensitive_markers(
        sanitized_text, markers=(ACCOUNT, QUERY_SECRET, API_KEY, SECRET_TOKEN, "Authorization", "x-api-key")
    )


def test_workflow_audit_detail_is_redacted():
    detail = {
        ACCOUNT: [f"account {ACCOUNT}"],
        f"key_{ACCOUNT}": {"value": f"/connected_accounts/{ACCOUNT}"},
        "run_id": SAFE_RUN_ID,
        "tool": "GITHUB_GET_A_REPOSITORY",
        "ca_fingerprint": "deadbeef",
    }
    blob = json.dumps(workflow_integration._sanitize_detail(detail), sort_keys=True)
    assert ACCOUNT not in blob
    assert "[REDACTED]" in blob
    assert str(SAFE_RUN_ID) in blob
    assert "GITHUB_GET_A_REPOSITORY" in blob
    assert "ca_fingerprint" in blob
