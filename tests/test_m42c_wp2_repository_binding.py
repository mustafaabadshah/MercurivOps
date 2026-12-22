"""WP-2 / BLK-01 regression tests: provider repository identity binding and live gate.

These tests use only offline fake provider transports. They demonstrate that the
current Composio contract addresses repositories by mutable owner/repo strings and
cannot prove provider-side stable repository identity; live qualification therefore
fails closed with LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING.
"""
from __future__ import annotations

import json

import httpx
import pytest

from foundation.v3.composio_adapter import (
    _ACTIVE_BOUND_IDENTITY,
    LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING,
    BoundExecutionIdentity,
    ComposioDenied,
    ComposioSessionAdapter,
    ComposioUnavailable,
    composio_user_id,
    inspect_provider_repository_binding,
    register_approved_fixture_transport,
    require_live_provider_repository_binding,
)

WORKSPACE = "ws-wp2"
USER = "u-wp2"
ENTITY = composio_user_id(WORKSPACE, USER)
ACCOUNT = "ca_wp2"
REPO_NAME = "fixture/repository"
REPO_ID = 31
TARGET_TOOL = "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"


class FakeProvider:
    """Configurable offline provider double for adversarial identity scenarios."""

    def __init__(
        self,
        *,
        repo_id=REPO_ID,
        full_name=REPO_NAME,
        verify_payload=None,
        verify_http=200,
        verify_raises=None,
        execute_payload=None,
        execute_http=200,
        execute_raises=None,
        on_verify=None,
        on_execute=None,
        account_http=200,
        account_status="ACTIVE",
        account_payload=None,
        account_raises=None,
    ):
        self.repo_id = repo_id
        self.full_name = full_name
        self.verify_payload = verify_payload
        self.verify_http = verify_http
        self.verify_raises = verify_raises
        self.execute_payload = execute_payload
        self.execute_http = execute_http
        self.execute_raises = execute_raises
        self.on_verify = on_verify
        self.on_execute = on_execute
        self.account_http = account_http
        self.account_status = account_status
        self.account_payload = account_payload
        self.account_raises = account_raises
        self.calls: list[dict] = []
        self._last_was_verify = False

    def _default_account(self):
        return {
            "connected_account_id": ACCOUNT,
            "user_id": ENTITY,
            "toolkit": {"slug": "github"},
            "external_account_id": "gh_wp2",
            "display_name": "wp2",
            "status": "ACTIVE",
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and "/connected_accounts/" in path:
            self.calls.append({"kind": "GET_ACCOUNT", "path": path})
            if self.account_raises is not None:
                raise self.account_raises
            if self.account_http != 200:
                return httpx.Response(self.account_http, json={"detail": "controlled account failure"})
            payload = self.account_payload if self.account_payload is not None else self._default_account()
            if self.account_payload is None:
                payload["status"] = self.account_status
            return httpx.Response(200, json=payload)
        if request.method == "POST" and "/tools/execute/" in path:
            slug = path.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode("utf-8"))
            arguments = body.get("arguments", {}) or {}
            if slug == "GITHUB_GET_A_REPOSITORY":
                is_verify = not self._last_was_verify
                self._last_was_verify = is_verify
            else:
                is_verify = False
                self._last_was_verify = False
            record = {
                "kind": "EXECUTE",
                "slug": slug,
                "arguments": arguments,
                "verify": is_verify,
            }
            self.calls.append(record)
            if is_verify:
                if self.verify_raises is not None:
                    raise self.verify_raises
                if self.on_verify is not None:
                    custom = self.on_verify(self, record)
                    if custom is not None:
                        return custom
                if self.verify_http != 200:
                    return httpx.Response(self.verify_http, json={"detail": "controlled verify failure"})
                payload = (
                    self.verify_payload
                    if self.verify_payload is not None
                    else {"data": {"id": self.repo_id, "full_name": self.full_name}}
                )
                return httpx.Response(200, json=payload)
            if self.execute_raises is not None:
                raise self.execute_raises
            if self.on_execute is not None:
                custom = self.on_execute(self, record)
                if custom is not None:
                    return custom
            if self.execute_http != 200:
                return httpx.Response(self.execute_http, json={"detail": "controlled execute failure"})
            payload = (
                self.execute_payload
                if self.execute_payload is not None
                else {"data": {"workflow_runs": [{"id": 1}]}}
            )
            return httpx.Response(200, json=payload)
        return httpx.Response(404, json={"detail": f"Unhandled path {path}"})


def _adapter(provider: FakeProvider, **kwargs) -> ComposioSessionAdapter:
    return ComposioSessionAdapter(
        api_key="controlled-wp2-key",
        transport=register_approved_fixture_transport(httpx.MockTransport(provider.handler)),
        **kwargs,
    )


def _execute(adapter: ComposioSessionAdapter, **overrides):
    kwargs = {
        "workspace_id": WORKSPACE,
        "user_id": USER,
        "connected_account_id": ACCOUNT,
        "tool_slug": TARGET_TOOL,
        "arguments": {"owner": "fixture", "repo": "repository"},
        "authorized_repository_full_name": REPO_NAME,
        "expected_repository_id": REPO_ID,
    }
    kwargs.update(overrides)
    return adapter.execute_governed_tool(**kwargs)


def _execute_slugs(provider: FakeProvider) -> list[str]:
    return [call["slug"] for call in provider.calls if call["kind"] == "EXECUTE"]


# ---------------------------------------------------------------------------
# Adversarial identity scenarios
# ---------------------------------------------------------------------------

def test_same_name_different_repository_id_denied_before_target_dispatch():
    provider = FakeProvider(verify_payload={"data": {"id": 99, "full_name": REPO_NAME}})
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied, match="canonical grant"):
        _execute(adapter)
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY"]
    assert all(not call["verify"] or call["slug"] == "GITHUB_GET_A_REPOSITORY" for call in provider.calls if call["kind"] == "EXECUTE")


def test_rename_between_verification_and_execution_is_not_provider_bound():
    """Provider rename after verification cannot be bound by owner/repo-string tool args.

    The adapter forwards mutable owner/repo strings only; the mock demonstrates that a
    provider rename between verification and target dispatch is not detectable through the
    current provider contract. Live qualification is therefore explicitly blocked (BLK-01).
    """
    provider = FakeProvider(
        on_execute=lambda _p, _record: httpx.Response(
            200,
            json={"data": {"workflow_runs": [], "repository_id": 404, "full_name": "fixture/renamed"}},
        )
    )
    adapter = _adapter(provider)
    result = _execute(adapter)
    target_calls = [
        call for call in provider.calls
        if call["kind"] == "EXECUTE" and call["slug"] == TARGET_TOOL
    ]
    assert len(target_calls) == 1
    assert target_calls[0]["arguments"] == {"owner": "fixture", "repo": "repository"}
    assert "repository_id" not in target_calls[0]["arguments"]
    # Adapter only reports the application-verified identity; it cannot prove provider target identity.
    assert result["repository"] == REPO_NAME
    assert result["repository_id"] == REPO_ID
    binding = inspect_provider_repository_binding()
    assert binding["provider_bound_stable_identity"] is False
    assert binding["numeric_repository_id_forwarded_to_provider"] is False
    assert binding["application_revalidation_is_defense_in_depth_only"] is True
    assert binding["live_qualification_permitted"] is False
    assert binding["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING


def test_rename_observed_at_verification_is_denied():
    provider = FakeProvider(full_name="fixture/renamed")
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied, match="does not match the requested repository"):
        _execute(adapter)
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY"]


def test_delete_recreate_same_name_is_detected_at_next_verification():
    provider = FakeProvider()
    adapter = _adapter(provider)
    first = _execute(adapter)
    assert first["repository_id"] == REPO_ID

    provider.repo_id = 32  # same name recreated by provider with new stable ID
    provider.calls.clear()
    with pytest.raises(ComposioDenied, match="canonical grant"):
        _execute(adapter)
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY"]


def test_recreated_repository_response_identity_mismatch_is_denied():
    provider = FakeProvider(
        on_execute=lambda _p, _record: httpx.Response(
            200, json={"data": {"id": 55, "full_name": REPO_NAME}}
        )
    )
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied, match="bound canonical repository id"):
        _execute(adapter, tool_slug="GITHUB_GET_A_REPOSITORY")
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY", "GITHUB_GET_A_REPOSITORY"]


def test_repository_transfer_or_name_change_is_denied():
    provider = FakeProvider(full_name="new-owner/repository")
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied):
        _execute(adapter)
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY"]

    provider2 = FakeProvider()
    adapter2 = _adapter(provider2)
    with pytest.raises(ComposioDenied, match="does not match authorized grant"):
        _execute(
            adapter2,
            arguments={"owner": "fixture", "repo": "other"},
            authorized_repository_full_name=REPO_NAME,
        )
    assert provider2.calls == []


def test_case_insensitive_canonical_identity_is_supported_without_encoding_ambiguity():
    provider = FakeProvider(full_name="fixture/repository")
    adapter = _adapter(provider)
    result = _execute(
        adapter,
        arguments={"owner": "FIXTURE", "repo": "REPOSITORY"},
        authorized_repository_full_name="Fixture/Repository",
    )
    assert result["repository"] == "fixture/repository"
    assert result["repository_id"] == REPO_ID

    ambiguous_variants = [
        {"owner": "fixture", "repo": "repository%2fextra"},
        {"owner": "fixture", "repo": "repository\\extra"},
        {"owner": " fixture", "repo": "repository"},
        {"owner": "fixture", "repo": "repository "},
        {"owner": "fixture/repository", "repo": "x"},
        {"owner": "ﬁxture", "repo": "repository"},
        {"owner": "fixture", "repo": "repo\u200bsitory"},
        {"repository": "fixture/repository/extra"},
        {"repository": "fixture/repository\n"},
        {"owner": "fixture", "repo": "repository", "repository": "fixture/repository"},
    ]
    for arguments in ambiguous_variants:
        provider.calls.clear()
        with pytest.raises(ComposioDenied):
            _execute(adapter, arguments=arguments)
        assert provider.calls == [], arguments


def test_canonical_grant_drift_and_bound_identity_conflicts_fail_closed():
    provider = FakeProvider()
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied, match="canonical grant"):
        _execute(adapter, expected_repository_id=99)
    assert _execute_slugs(provider) == ["GITHUB_GET_A_REPOSITORY"]

    for bad_id in (None, 0, -1, True, "31"):
        provider.calls.clear()
        with pytest.raises(ComposioDenied, match="numeric repository id"):
            _execute(adapter, expected_repository_id=bad_id)
        assert provider.calls == []

    bad_bounds = [
        BoundExecutionIdentity(
            workspace_id="ws-other", user_id=USER, composio_user_id=ENTITY,
            connected_account_id=ACCOUNT, toolkit="github", external_account_id="gh_wp2",
            repository_id=REPO_ID, repository_full_name=REPO_NAME, tool_slug=TARGET_TOOL,
        ),
        BoundExecutionIdentity(
            workspace_id=WORKSPACE, user_id=USER, composio_user_id=ENTITY,
            connected_account_id=ACCOUNT, toolkit="github", external_account_id="gh_wp2",
            repository_id=99, repository_full_name=REPO_NAME, tool_slug=TARGET_TOOL,
        ),
        BoundExecutionIdentity(
            workspace_id=WORKSPACE, user_id=USER, composio_user_id=ENTITY,
            connected_account_id=ACCOUNT, toolkit="github", external_account_id="gh_wp2",
            repository_id=REPO_ID, repository_full_name="fixture/other", tool_slug=TARGET_TOOL,
        ),
        BoundExecutionIdentity(
            workspace_id=WORKSPACE, user_id=USER, composio_user_id=ENTITY,
            connected_account_id=ACCOUNT, toolkit="github", external_account_id="gh_wp2",
            repository_id=REPO_ID, repository_full_name=REPO_NAME, tool_slug="GITHUB_GET_A_COMMIT",
        ),
    ]
    for bound in bad_bounds:
        provider.calls.clear()
        with pytest.raises(ComposioDenied, match="bound execution identity"):
            _execute(adapter, bound_identity=bound)
        assert provider.calls == []


def test_target_substitution_and_final_boundary_rejection():
    provider = FakeProvider()
    adapter = _adapter(provider)
    with pytest.raises(ComposioDenied):
        _execute(
            adapter,
            arguments={"owner": "victim", "repo": "private"},
            authorized_repository_full_name=REPO_NAME,
        )
    assert provider.calls == []

    valid_bound = BoundExecutionIdentity(
        workspace_id=WORKSPACE,
        user_id=USER,
        composio_user_id=ENTITY,
        connected_account_id=ACCOUNT,
        toolkit="github",
        external_account_id="gh_wp2",
        repository_id=REPO_ID,
        repository_full_name=REPO_NAME,
        tool_slug=TARGET_TOOL,
    )
    token = _ACTIVE_BOUND_IDENTITY.set(valid_bound)
    try:
        with pytest.raises(ComposioDenied, match="mismatched repository target"):
            adapter._execute_tool_raw(
                expected_entity=ENTITY,
                connected_account_id=ACCOUNT,
                tool_slug=TARGET_TOOL,
                arguments={"owner": "victim", "repo": "private"},
            )
        with pytest.raises(ComposioDenied, match="mismatched bound identity"):
            adapter._execute_tool_raw(
                expected_entity=composio_user_id("ws-other", USER),
                connected_account_id=ACCOUNT,
                tool_slug=TARGET_TOOL,
                arguments={"owner": "fixture", "repo": "repository"},
            )
    finally:
        _ACTIVE_BOUND_IDENTITY.reset(token)
    assert provider.calls == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"verify_payload": {"data": {"id": "31", "full_name": REPO_NAME}}},
        {"verify_payload": {"data": {"id": True, "full_name": REPO_NAME}}},
        {"verify_payload": {"data": {"id": 0, "full_name": REPO_NAME}}},
        {"verify_payload": {"data": {"id": -1, "full_name": REPO_NAME}}},
        {"verify_payload": {"data": {"full_name": REPO_NAME}}},
        {"verify_payload": {"data": {"id": REPO_ID}}},
        {"verify_payload": {"data": {"id": REPO_ID, "full_name": "not a repo"}}},
        {"verify_payload": {"data": {"id": REPO_ID, "full_name": "fixture/other"}}},
        {"verify_payload": {"data": "not-a-dict"}},
        {"verify_payload": {"data": "[1, 2, 3]"}},
    ],
)
def test_malformed_provider_repository_identity_is_denied(overrides):
    provider = FakeProvider(**overrides)
    adapter = _adapter(provider)
    with pytest.raises((ComposioDenied, ComposioUnavailable)):
        _execute(adapter)
    assert TARGET_TOOL not in _execute_slugs(provider)


@pytest.mark.parametrize(
    ("kwargs", "exc_type"),
    [
        ({"verify_http": 403}, ComposioDenied),
        ({"verify_http": 404}, ComposioDenied),
        ({"verify_http": 500}, ComposioUnavailable),
        ({"verify_raises": httpx.ConnectError("controlled transport failure")}, ComposioUnavailable),
        ({"verify_payload": None, "verify_raises": ValueError("bad json")}, ComposioUnavailable),
        ({"account_http": 403}, ComposioDenied),
        ({"account_http": 500}, ComposioUnavailable),
        ({"account_raises": httpx.ConnectError("controlled transport failure")}, ComposioUnavailable),
        ({"account_status": "INACTIVE"}, ComposioDenied),
        (
            {
                "account_payload": {
                    "connected_account_id": ACCOUNT,
                    "toolkit": {"slug": "github"},
                    "status": "ACTIVE",
                }
            },
            ComposioDenied,
        ),
        (
            {
                "account_payload": {
                    "connected_account_id": ACCOUNT,
                    "user_id": composio_user_id("ws-other", USER),
                    "toolkit": {"slug": "github"},
                    "external_account_id": "gh_wp2",
                    "status": "ACTIVE",
                }
            },
            ComposioDenied,
        ),
    ],
)
def test_unavailable_or_malformed_provider_identity_fails_closed(kwargs, exc_type):
    provider = FakeProvider(**kwargs)
    adapter = _adapter(provider)
    with pytest.raises(exc_type):
        _execute(adapter)
    assert TARGET_TOOL not in _execute_slugs(provider)


# ---------------------------------------------------------------------------
# Live qualification gate
# ---------------------------------------------------------------------------

def test_live_boundary_blocks_provider_dispatch_when_binding_unprovable(monkeypatch):
    def fail_client(*_args, **_kwargs):
        raise AssertionError("live provider HTTP client must not be constructed")

    monkeypatch.setattr(httpx, "Client", fail_client)
    adapter = ComposioSessionAdapter(
        api_key="controlled-live-key",
        transport=None,
        execution_mode="session",
    )
    assert adapter.live_boundary is True
    preflight = adapter.inspect_live_qualification_preflight()
    assert preflight["live_boundary"] is True
    assert preflight["live_qualification_permitted"] is False
    assert preflight["provider_repository_binding"]["provider_bound_stable_identity"] is False
    assert LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING in preflight["blocked_codes"]

    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING):
        _execute(adapter)
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING):
        adapter.verify_repository_access(
            workspace_id=WORKSPACE,
            user_id=USER,
            connected_account_id=ACCOUNT,
            repository_full_name=REPO_NAME,
        )
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING):
        adapter._execute_tool_raw(
            expected_entity=ENTITY,
            connected_account_id=ACCOUNT,
            tool_slug=TARGET_TOOL,
            arguments={"owner": "fixture", "repo": "repository"},
        )
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_PROVIDER_REPOSITORY_BINDING):
        require_live_provider_repository_binding()


def test_live_gate_preserves_unconfigured_unavailable_semantics(monkeypatch):
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    adapter = ComposioSessionAdapter(transport=None, execution_mode="session")
    with pytest.raises(ComposioUnavailable):
        _execute(adapter)


def test_controlled_fixture_transport_remains_explicitly_scoped():
    provider = FakeProvider()
    adapter = _adapter(provider)
    assert adapter.live_boundary is False
    assert _execute(adapter)["repository_id"] == REPO_ID
    # Fixture transport is not live qualification proof.
    assert adapter.inspect_live_qualification_preflight()["live_qualification_permitted"] is False
