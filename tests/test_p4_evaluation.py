"""P4 toolkit contract test."""
from __future__ import annotations

import httpx
import pytest

from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    ComposioDenied,
    ComposioSessionAdapter,
    register_approved_fixture_transport,
)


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
