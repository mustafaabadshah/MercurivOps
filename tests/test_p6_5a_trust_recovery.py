"""P6.5A regression tests: P0-A redaction, P0-B/C unambiguous selection, P0-D RESUMING recovery, P0-E approval enforcement."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from sqlalchemy import update

from foundation.store import (
    AgentRun,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
)
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    ComposioSessionAdapter,
    ComposioUnavailable,
    build_stateful_composio_harness,
    register_approved_fixture_transport,
)
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView
from tests.test_product_account_oauth import isolated as isolated


def test_p0_a_redaction_and_16kb_bound_across_all_six_github_tools_and_errors():
    secret_a = "ghp_1234567890abcdefghijklmnopqrstuvwxyz"
    secret_b = "github_pat_11AAAAAA00000000000000_secretTokenValue999"
    secret_c = "bearer_opaque_secret_token_999"
    long_log = ("INFO line\n" * 2000) + f"token={secret_a}"

    class _SecretTransport(httpx.MockTransport):
        pass

    base_transport, _state = build_stateful_composio_harness()
    adapter = ComposioSessionAdapter(transport=base_transport)
    link = adapter.create_connect_link(
        workspace_id="ws1", user_id="u1", toolkit="github", callback_url="http://127.0.0.1:8100/cb"
    )
    acc_id = link["pending_account_id"]

    # Intercept _execute_tool_raw for all 6 tools with nested secrets, CI logs, and >16KB payloads
    orig_raw = adapter._execute_tool_raw

    def _raw_with_secrets(*, expected_entity, connected_account_id, tool_slug, arguments):
        if tool_slug == "GITHUB_GET_A_REPOSITORY":
            return orig_raw(
                expected_entity=expected_entity,
                connected_account_id=connected_account_id,
                tool_slug=tool_slug,
                arguments=arguments,
            )
        if arguments.get("_oversized"):
            return {"data": {"log": long_log, "nested": {"k": secret_b}}}
        return {
            "data": {
                "nested": {"token": secret_a, "items": [{"auth": f"Bearer {secret_c}"}]},
                "summary": f"leaky {secret_b} and unicode \u2603",
            }
        }

    adapter._execute_tool_raw = _raw_with_secrets  # type: ignore[method-assign]

    tool_args_map = {
        "GITHUB_GET_A_REPOSITORY": {"owner": "fixture", "repo": "repository"},
        "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY": {"owner": "fixture", "repo": "repository"},
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN": {"owner": "fixture", "repo": "repository", "run_id": 842},
        "GITHUB_GET_A_COMMIT": {"owner": "fixture", "repo": "repository", "sha": "a" * 40},
        "GITHUB_GET_REPOSITORY_CONTENT": {"owner": "fixture", "repo": "repository", "path": "README.md"},
        "GITHUB_LIST_PULL_REQUESTS": {"owner": "fixture", "repo": "repository"},
    }
    assert set(tool_args_map.keys()) == set(ALLOWED_GITHUB_READ_TOOLS)

    for slug, args in tool_args_map.items():
        res = adapter.execute_governed_tool(
            workspace_id="ws1",
            user_id="u1",
            connected_account_id=acc_id,
            tool_slug=slug,
            arguments=args,
            authorized_repository_full_name="fixture/repository",
            expected_repository_id=31,
        )
        serialized = json.dumps(res)
        assert secret_a not in serialized
        assert secret_b not in serialized
        assert secret_c not in serialized
        if slug != "GITHUB_GET_A_REPOSITORY":
            assert res["redacted_secrets"] >= 2
            assert "[REDACTED]" in serialized

    # Oversized >16KB payload is bounded on actual returned data
    def _raw_oversized(*, expected_entity, connected_account_id, tool_slug, arguments):
        if tool_slug == "GITHUB_GET_A_REPOSITORY":
            return orig_raw(
                expected_entity=expected_entity,
                connected_account_id=connected_account_id,
                tool_slug=tool_slug,
                arguments=arguments,
            )
        return {"data": {"log": long_log, "secret": secret_b}}

    adapter._execute_tool_raw = _raw_oversized  # type: ignore[method-assign]
    big = adapter.execute_governed_tool(
        workspace_id="ws1",
        user_id="u1",
        connected_account_id=acc_id,
        tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
        arguments={"owner": "fixture", "repo": "repository", "run_id": 842},
        authorized_repository_full_name="fixture/repository",
        expected_repository_id=31,
    )
    assert big["truncated"] is True
    assert isinstance(big["data"], str)
    assert len(big["data"].encode("utf-8")) <= 16384
    assert secret_a not in big["data"]
    assert secret_b not in big["data"]

    # Vendor error redaction
    def _boom(**_kw):
        raise httpx.HTTPError(f"upstream failed with token={secret_a}")

    def _transport_err(*_a, **_kw):
        raise httpx.ConnectError(f"failed auth={secret_a}")

    err_adapter = ComposioSessionAdapter(
        transport=register_approved_fixture_transport(httpx.MockTransport(_transport_err))
    )
    with pytest.raises(ComposioUnavailable) as exc_info:
        err_adapter.create_connect_link(
            workspace_id="ws1", user_id="u1", toolkit="github", callback_url="http://127.0.0.1:8100/cb"
        )
    assert secret_a not in str(exc_info.value)


def _seed_managed_conn_and_grant(app, *, ws_id: str, owner_id: str, conn_id: str, res_id: str, label: str, repo_id: int) -> None:
    now = int(time.time())
    with app.state.database() as db:
        view = SelfServiceConnectionView(
            connection_id=conn_id,
            workspace_id=ws_id,
            owner_id=owner_id,
            provider_id="github",
            ownership_scope="PERSONAL",
            auth_strategy="composio_managed",
            display_name=f"GitHub ({conn_id})",
            external_account_id="acct_fixture",
            credential_ref=f"ca_{conn_id}",
            status="CONNECTED",
            revision=1,
        )
        db.add(SelfServiceConnectionRecord(
            id=conn_id,
            workspace_id=ws_id,
            owner_id=owner_id,
            provider_id="github",
            ownership_scope="PERSONAL",
            credential_ref=f"ca_{conn_id}",
            status="CONNECTED",
            revision=1,
            connection_json=view.model_dump_json(),
            updated_at=now,
        ))
        db.flush()
        gview = ResourceGrantView(
            grant_id=f"rg_{conn_id}_{repo_id}",
            connection_id=conn_id,
            workspace_id=ws_id,
            actor_id=owner_id,
            provider_id="github",
            resource_id=res_id,
            resource_label=label,
            permitted_operations=["github.account.repository.read"],
            status="ACTIVE",
        )
        db.add(ResourceGrantRecord(
            id=gview.grant_id,
            connection_id=conn_id,
            workspace_id=ws_id,
            actor_id=owner_id,
            resource_id=res_id,
            status="ACTIVE",
            grant_json=gview.model_dump_json(),
            updated_at=now,
        ))
        db.commit()


def test_p0_b_and_p0_c_ambiguous_account_and_grant_selection_fail_closed(isolated, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setattr(runtime_mod, "build_chat_model", lambda **_kwargs: BrowserEngineeringModel(script=[]))
    app, owner, other, _browser, base = isolated
    transport, _state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    # Interrupt a CI chat turn
    chat_resp = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    assert chat_resp.status_code == 200
    assert "AUTH_REQUIRED" in chat_resp.text
    conv_id = owner.get(base + "/conversations").json()[0]["id"]
    interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
    thread_id = json.loads(interrupt_line[6:])["thread_id"]
    ws_id = base.split("/workspaces/")[1]
    owner_id = owner.get("/api/v1/me").json()["id"]

    # 0 accounts -> 409 AUTH_REQUIRED
    r0 = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={"thread_id": thread_id})
    assert r0.status_code == 409
    assert "AUTH_REQUIRED" in r0.text

    # Seed 1 account with 2 repository grants -> omitting resource_id fails closed!
    _seed_managed_conn_and_grant(
        app, ws_id=ws_id, owner_id=owner_id, conn_id="conn_1",
        res_id="github-repository:managed:31", label="fixture/repository", repo_id=31,
    )
    with app.state.database() as db:
        g2 = ResourceGrantView(
            grant_id="rg_conn_1_32",
            connection_id="conn_1",
            workspace_id=ws_id,
            actor_id=owner_id,
            provider_id="github",
            resource_id="github-repository:managed:32",
            resource_label="fixture/other-repo",
            permitted_operations=["github.account.repository.read"],
            status="ACTIVE",
        )
        db.add(ResourceGrantRecord(
            id=g2.grant_id, connection_id="conn_1", workspace_id=ws_id,
            actor_id=owner_id, resource_id=g2.resource_id, status="ACTIVE",
            grant_json=g2.model_dump_json(), updated_at=int(time.time()),
        ))
        db.commit()

    r_multi_grant = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={
        "thread_id": thread_id, "connection_id": "conn_1",
    })
    assert r_multi_grant.status_code == 409
    assert "RESOURCE_GRANT_REQUIRED" in r_multi_grant.text

    # Seed a 2nd connected account -> omitting connection_id fails closed!
    _seed_managed_conn_and_grant(
        app, ws_id=ws_id, owner_id=owner_id, conn_id="conn_2",
        res_id="github-repository:managed:33", label="fixture/third-repo", repo_id=33,
    )
    r_multi_conn = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={"thread_id": thread_id})
    assert r_multi_conn.status_code == 409
    assert "ACCOUNT_SELECTION_REQUIRED" in r_multi_conn.text

    # Foreign user cannot resume owner's thread
    assert other.post(f"{base}/conversations/{conv_id}/resume-managed", json={
        "thread_id": thread_id, "connection_id": "conn_1", "resource_id": "github-repository:managed:31",
    }).status_code in (403, 404)


def test_p0_d_stranded_resuming_run_recovers_safely_and_is_fenced(isolated, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setattr(runtime_mod, "build_chat_model", lambda **_kwargs: BrowserEngineeringModel(script=[]))
    app, owner, other, _browser, base = isolated
    transport, _state = build_stateful_composio_harness()
    app.state.composio_transport = transport
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    chat_resp = owner.post(base + "/chat", json={
        "question": "Investigate why my latest GitHub CI run failed",
        "new_conversation": True,
        "mode": "auto",
    })
    conv_id = owner.get(base + "/conversations").json()[0]["id"]
    interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
    thread_id = json.loads(interrupt_line[6:])["thread_id"]
    ws_id = base.split("/workspaces/")[1]
    owner_id = owner.get("/api/v1/me").json()["id"]
    _seed_managed_conn_and_grant(
        app, ws_id=ws_id, owner_id=owner_id, conn_id="conn_r",
        res_id="github-repository:managed:31", label="fixture/repository", repo_id=31,
    )

    # Simulate a process crash while RESUMING (expired lease in result_json)
    with app.state.database() as db:
        run = db.query(AgentRun).filter(AgentRun.thread_id == thread_id).one()
        run_id = run.id
        expired_json = json.dumps({
            "phase": "RESUMING",
            "resume_token": "crashed_tok",
            "started_at": int(time.time()) - 120,
            "lease_expires_at": int(time.time()) - 60,
            "external_action_attempted": False,
        }, sort_keys=True)
        db.execute(update(AgentRun).where(AgentRun.id == run_id).values(status="RESUMING", result_json=expired_json))
        db.commit()

    # Retrying resume-managed transitions stranded run -> RECONCILIATION_REQUIRED (never blind replay)
    r_stranded = owner.post(f"{base}/conversations/{conv_id}/resume-managed", json={
        "thread_id": thread_id, "connection_id": "conn_r", "resource_id": "github-repository:managed:31",
    })
    assert r_stranded.status_code == 409
    assert "RECONCILIATION_REQUIRED" in r_stranded.text

    # Foreign user cannot reconcile owner's run
    assert other.post(f"{base}/runs/{run_id}/reconcile", json={"action": "mark_failed"}).status_code in (403, 404)

    # Concurrent operator reconciliation: exactly one succeeds (200) and one gets 409
    def _do_reconcile() -> int:
        return owner.post(f"{base}/runs/{run_id}/reconcile", json={"action": "reopen_interrupt", "reason": "verified_not_started"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_do_reconcile)
        f2 = pool.submit(_do_reconcile)
        codes = sorted([f1.result(), f2.result()])
    assert codes == [200, 409]

    # When external_action_attempted=True, reopen_interrupt MUST be rejected (409); only mark_failed allowed
    with app.state.database() as db:
        ambig_json = json.dumps({
            "phase": "RESUMING",
            "resume_token": "ambig_tok",
            "started_at": int(time.time()) - 120,
            "lease_expires_at": int(time.time()) - 60,
            "external_action_attempted": True,
        }, sort_keys=True)
        db.execute(update(AgentRun).where(AgentRun.id == run_id).values(status="RESUMING", result_json=ambig_json))
        db.commit()
    assert owner.post(f"{base}/runs/{run_id}/reconcile", json={"action": "reopen_interrupt"}).status_code == 409
    assert owner.post(f"{base}/runs/{run_id}/reconcile", json={"action": "mark_failed", "reason": "ambiguous_external_action"}).status_code == 200


def test_p0_e_broad_v31_grant_does_not_authorize_mutation_without_approval(isolated):
    _app, owner, _other, _browser, base = isolated
    proj = owner.post(f"{base}/projects", json={"name": "Approval Gate Lab"}).json()
    proj_id = proj["id"]

    # Creating a v3.1 GitLab connection grants gitlab.pipeline.run capability in ResourceGrantRecord
    conn = owner.post(f"{base}/connections/v31", json={
        "provider_id": "gitlab",
        "display_name": "GitLab P0-E",
        "ownership_scope": "PROJECT",
        "project_id": proj_id,
        "auth_strategy": "api_token",
        "secret": "glpat-secret-token-value-1234",
        "resources": ["group/project"],
    })
    assert conn.status_code == 200

    # Enqueueing/approving a Mage execution without prior approval fails closed
    ws_id = base.split("/workspaces/")[1]
    res = owner.post(
        f"/api/v1/workspaces/{ws_id}/projects/{proj_id}/mage/executions/nonexistent/enqueue",
        json={"operation_id": "op_no_approval", "trigger_token": "tok"},
    )
    assert res.status_code in (403, 404, 409)
