"""WP-3 / BLK-02 regression tests: fail-closed vendor tool policy preflight."""
from __future__ import annotations

import os

import httpx
import pytest

from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED,
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    inspect_composio_tool_policy,
    inspect_vendor_tool_policy_preflight,
    validate_vendor_tool_policy_preflight,
)

EXACT_SIX = [
    "GITHUB_GET_A_REPOSITORY",
    "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
    "GITHUB_GET_A_COMMIT",
    "GITHUB_GET_REPOSITORY_CONTENT",
    "GITHUB_LIST_PULL_REQUESTS",
]


def _no_http(monkeypatch):
    def fail_client(*_args, **_kwargs):
        raise AssertionError("vendor preflight must never construct an HTTP client")

    monkeypatch.setattr(httpx, "Client", fail_client)


def test_exact_allowed_tool_set_is_frozen_six():
    assert sorted(ALLOWED_GITHUB_READ_TOOLS) == sorted(EXACT_SIX)
    state = inspect_vendor_tool_policy_preflight(EXACT_SIX, semantics_verified=True)
    assert state["exact_allowed_tools"] == sorted(EXACT_SIX)


def test_inspect_policy_preserves_legacy_keys_and_adds_explicit_state():
    unavailable = inspect_composio_tool_policy()
    assert unavailable["server_policy_aligned"] is True
    assert unavailable["server_allowlist"] == sorted(EXACT_SIX)
    assert unavailable["vendor_policy_available"] is False
    assert unavailable["vendor_policy_aligned"] is False
    assert unavailable["live_qualification_permitted"] is False
    assert unavailable["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED

    aligned_unverified = inspect_composio_tool_policy(sorted(ALLOWED_GITHUB_READ_TOOLS))
    assert aligned_unverified["vendor_policy_aligned"] is True  # legacy alignment key preserved
    assert aligned_unverified["vendor_policy_available"] is True
    assert aligned_unverified["vendor_policy_matches_server"] is True
    assert aligned_unverified["semantics_verified"] is False
    assert aligned_unverified["live_qualification_permitted"] is False
    assert aligned_unverified["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED

    aligned_verified = inspect_composio_tool_policy(
        sorted(ALLOWED_GITHUB_READ_TOOLS), semantics_verified=True
    )
    assert aligned_verified["vendor_policy_aligned"] is True
    assert aligned_verified["semantics_verified"] is True
    assert aligned_verified["live_qualification_permitted"] is True
    assert aligned_verified["blocked_code"] is None
    assert "verified semantics" in aligned_verified["reason"]


def test_empty_vendor_restriction_is_rejected_even_with_claimed_semantics():
    for semantics in (False, True):
        state = inspect_vendor_tool_policy_preflight([], semantics_verified=semantics)
        assert state["vendor_policy_available"] is True
        assert state["vendor_empty_restriction"] is True
        assert state["vendor_policy_matches_server"] is False
        assert state["live_qualification_permitted"] is False
        assert state["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        assert "empty" in state["reason"].lower()
        with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
            validate_vendor_tool_policy_preflight([], semantics_verified=semantics)


def test_mismatched_vendor_policy_is_rejected():
    mismatched = [tool for tool in EXACT_SIX if tool != "GITHUB_LIST_PULL_REQUESTS"]
    state = inspect_vendor_tool_policy_preflight(mismatched, semantics_verified=True)
    assert state["vendor_policy_available"] is True
    assert state["vendor_policy_matches_server"] is False
    assert state["vendor_missing_tools"] == ["GITHUB_LIST_PULL_REQUESTS"]
    assert state["vendor_broader_than_server"] is False
    assert state["live_qualification_permitted"] is False
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        validate_vendor_tool_policy_preflight(mismatched, semantics_verified=True)


def test_broader_vendor_policy_is_rejected():
    broader = [*EXACT_SIX, "GITHUB_CREATE_AN_ISSUE", "COMPOSIO_RAW_HTTP"]
    state = inspect_vendor_tool_policy_preflight(broader, semantics_verified=True)
    assert state["vendor_policy_available"] is True
    assert state["vendor_policy_matches_server"] is False
    assert state["vendor_broader_than_server"] is True
    assert state["vendor_extra_tools"] == ["COMPOSIO_RAW_HTTP", "GITHUB_CREATE_AN_ISSUE"]
    assert state["live_qualification_permitted"] is False
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        validate_vendor_tool_policy_preflight(broader, semantics_verified=True)


@pytest.mark.parametrize("vendor_value", [None, "not-a-list", 42, [123], [""], ["   "]])
def test_unavailable_or_malformed_vendor_policy_is_rejected(vendor_value):
    state = inspect_vendor_tool_policy_preflight(vendor_value, semantics_verified=True)
    assert state["vendor_policy_available"] is False
    assert state["live_qualification_permitted"] is False
    assert state["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        validate_vendor_tool_policy_preflight(vendor_value, semantics_verified=True)


def test_unknown_or_unverified_semantics_are_rejected():
    for semantics in (False, None, 0, "yes", 1):
        state = inspect_vendor_tool_policy_preflight(EXACT_SIX, semantics_verified=semantics)
        assert state["live_qualification_permitted"] is False
        assert state["semantics_verified"] is False
        assert state["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
        with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
            validate_vendor_tool_policy_preflight(EXACT_SIX, semantics_verified=semantics)


def test_exact_six_fixture_accepted_only_when_explicitly_verified():
    state = validate_vendor_tool_policy_preflight(EXACT_SIX, semantics_verified=True)
    assert state["vendor_policy_available"] is True
    assert state["vendor_policy_matches_server"] is True
    assert state["semantics_verified"] is True
    assert state["live_qualification_permitted"] is True
    assert state["blocked_code"] is None
    for key in (
        "exact_allowed_tools",
        "vendor_policy_available",
        "semantics_verified",
        "live_qualification_permitted",
        "blocked_code",
        "reason",
    ):
        assert key in state


def test_preflight_makes_no_external_request_or_vendor_configuration_change(monkeypatch):
    _no_http(monkeypatch)
    env_before = dict(os.environ)
    cases = [
        (None, False),
        ([], False),
        ([], True),
        ([*EXACT_SIX, "GITHUB_CREATE_AN_ISSUE"], True),
        (EXACT_SIX[:-1], True),
        (EXACT_SIX, False),
        (EXACT_SIX, True),
    ]
    for vendor_tools, semantics in cases:
        inspect_composio_tool_policy(vendor_tools, semantics_verified=semantics)
        inspect_vendor_tool_policy_preflight(vendor_tools, semantics_verified=semantics)
        try:
            validate_vendor_tool_policy_preflight(vendor_tools, semantics_verified=semantics)
        except ComposioDenied:
            pass
    assert dict(os.environ) == env_before


def test_live_create_session_fails_closed_when_vendor_policy_unverified(monkeypatch):
    _no_http(monkeypatch)
    adapter = ComposioSessionAdapter(
        api_key="controlled-live-key",
        transport=None,
        execution_mode="session",
    )
    preflight = adapter.vendor_policy_preflight
    assert preflight["vendor_policy_available"] is False
    assert preflight["live_qualification_permitted"] is False
    assert preflight["blocked_code"] == LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED
    live = adapter.inspect_live_qualification_preflight()
    assert LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED in live["blocked_codes"]
    with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
        adapter.create_session(workspace_id="ws-wp3", user_id="u-wp3")


def test_live_account_provider_operations_fail_closed_before_http_when_vendor_policy_unverified(monkeypatch):
    _no_http(monkeypatch)
    adapter = ComposioSessionAdapter(
        api_key="controlled-live-key",
        transport=None,
        execution_mode="session",
    )
    operations = (
        lambda: adapter.create_connect_link(
            workspace_id="ws-wp3",
            user_id="u-wp3",
            callback_url="https://app.example.test/callback",
        ),
        lambda: adapter.verify_connected_account(
            workspace_id="ws-wp3",
            user_id="u-wp3",
            connected_account_id="ca_wp3",
        ),
        lambda: adapter.disconnect_account(
            workspace_id="ws-wp3",
            user_id="u-wp3",
            connected_account_id="ca_wp3",
        ),
    )
    for operation in operations:
        with pytest.raises(ComposioDenied, match=LIVE_QUALIFICATION_BLOCKED_VENDOR_POLICY_UNVERIFIED):
            operation()


def test_live_verified_six_vendor_policy_allows_client_construction_without_contacting_vendor(monkeypatch):
    constructed = []

    class _NoopClient:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_client(*args, **kwargs):
        constructed.append(kwargs)
        return _NoopClient()

    monkeypatch.setattr(httpx, "Client", fake_client)
    adapter = ComposioSessionAdapter(
        api_key="controlled-live-key",
        transport=None,
        execution_mode="session",
        vendor_restricted_tools=EXACT_SIX,
        vendor_policy_semantics_verified=True,
    )
    with adapter._client() as client:
        assert isinstance(client, _NoopClient)
    assert len(constructed) == 1
    assert constructed[0]["base_url"]



def test_adapter_preflight_state_accepts_explicitly_verified_six_without_contacting_vendor():
    adapter = ComposioSessionAdapter(
        api_key="controlled-live-key",
        transport=None,
        execution_mode="session",
        vendor_restricted_tools=EXACT_SIX,
        vendor_policy_semantics_verified=True,
    )
    preflight = adapter.vendor_policy_preflight
    assert preflight["vendor_policy_available"] is True
    assert preflight["vendor_policy_matches_server"] is True
    assert preflight["semantics_verified"] is True
    assert preflight["live_qualification_permitted"] is True
    assert preflight["blocked_code"] is None


def test_fixture_transport_remains_scoped_and_does_not_claim_live_alignment():
    transport, _state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(transport=transport)
    session = adapter.create_session(workspace_id="ws-wp3", user_id="u-wp3")
    assert session["session_id"]
    assert adapter.live_boundary is False
    # Controlled fixture sessions do not establish live vendor policy alignment.
    assert adapter.inspect_live_qualification_preflight()["live_qualification_permitted"] is False
