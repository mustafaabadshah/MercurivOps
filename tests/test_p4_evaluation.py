"""P4 evaluation suite, cache/usage accounting, error recovery, and toolkit contract tests."""
from __future__ import annotations

import httpx
import pytest

from foundation.agent_runtime.p4_evaluation import run_p4_evaluation_suite
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    ComposioDenied,
    ComposioSessionAdapter,
    register_approved_fixture_transport,
)


def test_p4_eight_scenario_evaluation_and_accounting(tmp_path):
    results = run_p4_evaluation_suite(tmp_dir=tmp_path, live_model=False)
    assert len(results) == 8
    assert all(r.success and r.security_passed for r in results), [r for r in results if not r.success]

    # Verify cache_read / cache_write / reasoning accounting when usage_metadata is present
    ci = next(r for r in results if r.scenario_id == "ci_failure_diagnosis")
    assert ci.usage_known is True
    assert ci.input_tokens > 0 and ci.output_tokens > 0
    assert ci.cache_read_tokens > 0 and ci.cache_write_tokens > 0 and ci.reasoning_tokens > 0
    assert ci.model_calls >= 2 and ci.tool_calls >= 2

    # Missing usage metadata must be marked unknown (None), never silently 0
    ev = next(r for r in results if r.scenario_id == "evidence_vs_assumption")
    assert ev.usage_known is False
    assert ev.input_tokens is None and ev.output_tokens is None


def test_p4_live_model_requires_explicit_authorization(tmp_path):
    with pytest.raises(PermissionError, match="explicit owner authorization"):
        run_p4_evaluation_suite(tmp_dir=tmp_path, live_model=True, authorize_live_model=False, provider="omniroute")
    with pytest.raises(ValueError, match="Pin an explicit effective model"):
        run_p4_evaluation_suite(tmp_dir=tmp_path, live_model=True, authorize_live_model=True, provider="omniroute", model=None, max_cost_usd=1.0)
    with pytest.raises(PermissionError, match="max_cost_usd > 0"):
        run_p4_evaluation_suite(tmp_dir=tmp_path, live_model=True, authorize_live_model=True, provider="omniroute", model="gpt-4o-mini", max_cost_usd=0.0)


def test_p4_secondary_toolkit_provider_independence_without_live_activation():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/tool_router/session"):
            return httpx.Response(200, json={"session_id": "sess_gl_1"})
        if request.url.path.endswith("/tools/execute/GITLAB_LIST_PIPELINES"):
            return httpx.Response(200, json={"data": {"pipelines": [{"id": 44, "status": "failed"}]}})
        return httpx.Response(404, json={"detail": "Not found"})

    fixture_transport = register_approved_fixture_transport(httpx.MockTransport(handler))
    adapter = ComposioSessionAdapter(
        transport=fixture_transport,
        allowed_toolkits=frozenset({"github", "gitlab"}),
        allowed_tools_by_toolkit={
            "github": ALLOWED_GITHUB_READ_TOOLS,
            "gitlab": frozenset({"GITLAB_LIST_PIPELINES"}),
        },
    )
    sess = adapter.create_session(workspace_id="ws1", user_id="u1", toolkits=["gitlab"])
    assert sess["session_id"] == "sess_gl_1"
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id="ws1",
            user_id="u1",
            connected_account_id="ca_gl_1",
            tool_slug="GITLAB_LIST_PIPELINES",
            arguments={"repository": "group/proj"},
            authorized_repository_full_name="group/proj",
            expected_repository_id=44,
        )
    assert all("/tools/execute/" not in path for _method, path in calls)

    # Default production adapter must still reject unapproved toolkits (e.g. gitlab)
    default_adapter = ComposioSessionAdapter(transport=fixture_transport)
    with pytest.raises(ComposioDenied):
        default_adapter.create_session(workspace_id="ws1", user_id="u1", toolkits=["gitlab"])
