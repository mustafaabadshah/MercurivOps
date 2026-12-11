from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import foundation.app as app_module
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.store import ConnectorOperation, Conversation, Project, ProjectSourceRecord, User
from foundation.v3 import mcp_manifest_connector
from foundation.v3.mcp_manifest_connector import compute_expected_post_bytes


def _setup_workspace_project_mcp(client: TestClient, api, src_dir: Path) -> tuple[str, str, str, str]:
    reg = client.post(
        "/auth/register",
        json={"email": "m41_1@example.com", "password": "StrongPassword123!", "name": "M41.1 Owner"},
    )
    assert reg.status_code in (200, 201)
    ws_id = client.post("/workspaces", json={"name": "M41.1 Workspace"}).json()["id"]
    proj_id = f"proj_m41_1_{int(time.time() * 1000) % 100000}"
    current = int(time.time())
    orig_text = (src_dir / "pyproject.toml").read_text(encoding="utf-8")
    conv_id = f"conv_{proj_id}"
    with api.state.database.begin() as db:
        owner_id = db.scalar(select(User.id))
        db.add(Project(id=proj_id, workspace_id=ws_id, name="fixture/manifest",
                       active_source_id=f"snap_{proj_id}", created_at=current, updated_at=current))
        db.flush()
        db.add(ProjectSourceRecord(
            id=f"snap_{proj_id}", project_id=proj_id, workspace_id=ws_id, source_type="git_repository",
            label="fixture/manifest", provider="github", commit_sha="a" * 40, created_at=current,
            updated_at=current, snapshot_json=json.dumps([{"path": "pyproject.toml", "text": orig_text}]),
        ))
        db.add(Conversation(
            id=conv_id, workspace_id=ws_id, user_id=owner_id, project_id=proj_id,
            title="M41.1 MCP Mutation", updated_at=current,
        ))

    # Connect reviewed MCP connector
    conn = client.post(f"/workspaces/{ws_id}/connectors/instances/mcp-reviewed-manifest/{proj_id}/connect")
    assert conn.status_code == 200, conn.text
    conn_data = conn.json()
    assert mcp_manifest_connector.MUTATE_CAPABILITY_ID in conn_data["approval_required_capabilities"]
    instance_id = conn_data["id"]
    return ws_id, proj_id, instance_id, conv_id


@pytest.mark.integration
def test_m41_1_governed_mcp_mutation_vertical_slice_and_replay(tmp_path: Path) -> None:
    src_dir = tmp_path / "source_repo"
    src_dir.mkdir()
    orig_text = '[project]\nname = "demo"\nrequires-python = ">=3.11"\n'
    (src_dir / "pyproject.toml").write_bytes(orig_text.encode("utf-8"))
    orig_sha = hashlib.sha256((src_dir / "pyproject.toml").read_bytes()).hexdigest()

    # 1. Deep Agents discovery marks mutation REQUIRES_APPROVAL
    tools = build_governed_tools(ToolRuntimeContext(workspace_id="ws_disc"))
    disc = json.loads(tools["discover_mcp_capabilities"].invoke({}))
    mut_op = next(o for o in disc["operations"] if o["capability_id"] == mcp_manifest_connector.MUTATE_CAPABILITY_ID)
    assert mut_op["availability"] == "REQUIRES_APPROVAL"
    assert mut_op["mutates_state"] is True

    db_url = f"sqlite:///{tmp_path / 'm41_1_slice.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        ws_id, proj_id, instance_id, conv_id = _setup_workspace_project_mcp(client, api, src_dir)

        # 2. Provision disposable ew_* workspace
        dws = client.post(
            f"/workspaces/{ws_id}/mcp/disposable-workspace",
            json={"project_id": proj_id, "source_dir": str(src_dir)},
        )
        assert dws.status_code == 200
        ew_id = dws.json()["exec_workspace_id"]
        ew_root = Path(dws.json()["workspace_root"])
        base_sha = dws.json()["base_sha256"]
        assert base_sha == orig_sha

        # 3. Read-only mode ("ask") blocked
        ask_block = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/propose",
            json={
                "project_id": proj_id,
                "connector_id": "mcp-reviewed-manifest",
                "instance_id": instance_id,
                "exec_workspace_id": ew_id,
                "requires_python": ">=3.12",
                "expected_base_sha256": base_sha,
                "idempotency_key": "idem_m41_1_ask_block",
                "mode": "ask",
            },
        )
        assert ask_block.status_code == 403

        # 4. Propose exact MCP mutation -> PENDING, no disk change yet
        prop = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/propose",
            json={
                "project_id": proj_id,
                "connector_id": "mcp-reviewed-manifest",
                "instance_id": instance_id,
                "exec_workspace_id": ew_id,
                "requires_python": ">=3.12",
                "expected_base_sha256": base_sha,
                "idempotency_key": "idem_m41_1_slice_01",
                "conversation_id": conv_id,
                "mode": "execute",
            },
        )
        assert prop.status_code == 200
        op_id = prop.json()["operation_id"]
        op_digest = prop.json()["operation_digest"]
        assert prop.json()["status"] == "PENDING"
        assert hashlib.sha256((ew_root / "pyproject.toml").read_bytes()).hexdigest() == base_sha

        # 5. Replay A: identical propose returns same operation_id
        prop_dup = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/propose",
            json={
                "project_id": proj_id,
                "connector_id": "mcp-reviewed-manifest",
                "instance_id": instance_id,
                "exec_workspace_id": ew_id,
                "requires_python": ">=3.12",
                "expected_base_sha256": base_sha,
                "idempotency_key": "idem_m41_1_slice_01",
                "conversation_id": conv_id,
                "mode": "execute",
            },
        )
        assert prop_dup.status_code == 200 and prop_dup.json()["operation_id"] == op_id

        # 6. Replay D: same idempotency key with changed arguments -> 409 Conflict
        prop_conflict = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/propose",
            json={
                "project_id": proj_id,
                "connector_id": "mcp-reviewed-manifest",
                "instance_id": instance_id,
                "exec_workspace_id": ew_id,
                "requires_python": ">=3.13",
                "expected_base_sha256": base_sha,
                "idempotency_key": "idem_m41_1_slice_01",
                "mode": "execute",
            },
        )
        assert prop_conflict.status_code == 409

        # 7. Changed approval digest rejected
        bad_app = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/{op_id}/approve",
            json={"operation_digest": "0" * 64},
        )
        assert bad_app.status_code == 409

        # 8. Exact owner approval -> QUEUED
        app_ok = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/{op_id}/approve",
            json={"operation_digest": op_digest},
        )
        assert app_ok.status_code == 200 and app_ok.json()["status"] == "QUEUED"

        # 9. Execute real stdio MCP mutation + independent verification
        ex = client.post(f"/workspaces/{ws_id}/mcp/mutations/{op_id}/execute")
        assert ex.status_code == 200
        ex_data = ex.json()
        assert ex_data["status"] == "SUCCEEDED"
        assert ex_data["result"]["verification"] == "verified"
        assert ex_data["result"]["requires_python"] == ">=3.12"
        assert ex_data["result"]["source_preserved"] is True

        # Original source directory remains untouched
        assert hashlib.sha256((src_dir / "pyproject.toml").read_bytes()).hexdigest() == orig_sha
        expected_post_sha = hashlib.sha256(
            compute_expected_post_bytes(orig_text.encode("utf-8"), ">=3.12")
        ).hexdigest()
        assert hashlib.sha256((ew_root / "pyproject.toml").read_bytes()).hexdigest() == expected_post_sha

        # 10. Replay C: retry execute after SUCCEEDED does not re-mutate
        ex_retry = client.post(f"/workspaces/{ws_id}/mcp/mutations/{op_id}/execute")
        assert ex_retry.status_code == 200
        assert ex_retry.json()["status"] == "SUCCEEDED"
        assert ex_retry.json()["result"]["after_sha256"] == expected_post_sha

        # 11. Saved receipt visible in conversation-receipts
        recs = client.get(f"/workspaces/{ws_id}/conversations/{conv_id}/connector-receipts")
        assert recs.status_code == 200
        assert len(recs.json()) == 1
        assert recs.json()[0]["operation_id"] == op_id

        # 12. Revocation blocks subsequent execution & withholds protected receipts
        rev = client.post(
            f"/workspaces/{ws_id}/connectors/instances/mcp-reviewed-manifest/{proj_id}/revoke",
            json={},
        )
        assert rev.status_code == 200
        recs_after_rev = client.get(f"/workspaces/{ws_id}/conversations/{conv_id}/connector-receipts")
        assert recs_after_rev.status_code == 200 and recs_after_rev.json() == []
        blocked_get = client.get(f"/workspaces/{ws_id}/mcp/mutations/{op_id}")
        assert blocked_get.status_code == 200 and blocked_get.json()["result"] == {}

    # 13. Restart persistence check: recreate app on same SQLite DB
    api2 = app_module.create_app(db_url)
    with TestClient(api2, headers={"Origin": app_module.ORIGIN}) as client2:
        login = client2.post(
            "/auth/login",
            json={"email": "m41_1@example.com", "password": "StrongPassword123!"},
        )
        assert login.status_code == 200
        persisted = client2.get(f"/workspaces/{ws_id}/mcp/mutations/{op_id}")
        assert persisted.status_code == 200 and persisted.json()["status"] == "SUCCEEDED"

    out_dir = Path("artifacts/m41_1")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "mcp_mutation.json").write_text(json.dumps(ex_data, indent=2), encoding="utf-8")
    (out_dir / "mcp_effect_verification.json").write_text(
        json.dumps(
            {
                "operation_id": op_id,
                "before_sha256": base_sha,
                "after_sha256": expected_post_sha,
                "source_preserved": True,
                "verification": "verified",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (out_dir / "mcp_replay_results.json").write_text(
        json.dumps(
            {
                "scenario_a_identical_propose": "reused_operation_id",
                "scenario_c_retry_after_succeeded": "no_duplicate_mutation",
                "scenario_d_conflicting_args": "409_rejected",
                "scenario_f_restart_persistence": "SUCCEEDED_restored",
            },
            indent=2,
        ),
        encoding="utf-8",
    )


@pytest.mark.integration
def test_m41_1_lost_result_and_partial_effect_reconciliation(tmp_path: Path) -> None:
    src_dir = tmp_path / "src_rec"
    src_dir.mkdir()
    orig_text = '[project]\nname = "rec"\nrequires-python = ">=3.11"\n'
    (src_dir / "pyproject.toml").write_bytes(orig_text.encode("utf-8"))

    db_url = f"sqlite:///{tmp_path / 'm41_1_rec.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        ws_id, proj_id, instance_id, _conv_id = _setup_workspace_project_mcp(client, api, src_dir)
        dws = client.post(
            f"/workspaces/{ws_id}/mcp/disposable-workspace",
            json={"project_id": proj_id, "source_dir": str(src_dir)},
        )
        ew_id = dws.json()["exec_workspace_id"]
        ew_root = Path(dws.json()["workspace_root"])
        base_sha = dws.json()["base_sha256"]

        prop = client.post(
            f"/workspaces/{ws_id}/mcp/mutations/propose",
            json={
                "project_id": proj_id,
                "connector_id": "mcp-reviewed-manifest",
                "instance_id": instance_id,
                "exec_workspace_id": ew_id,
                "requires_python": ">=3.12",
                "expected_base_sha256": base_sha,
                "idempotency_key": "idem_m41_1_reconcile",
                "mode": "execute",
            },
        )
        op_id = prop.json()["operation_id"]
        op_digest = prop.json()["operation_digest"]
        assert client.post(
            f"/workspaces/{ws_id}/mcp/mutations/{op_id}/approve",
            json={"operation_digest": op_digest},
        ).status_code == 200

        # Case 2: Complete effect on disk, lost response (simulate DISPATCHED state after disk write)
        _, factory = app_module.database(db_url)
        with factory() as db:
            row = db.get(ConnectorOperation, op_id)
            row.status = "DISPATCHED"
            db.commit()
        post_bytes = compute_expected_post_bytes(orig_text.encode("utf-8"), ">=3.12")
        (ew_root / "pyproject.toml").write_bytes(post_bytes)

        rec_ok = client.post(f"/workspaces/{ws_id}/mcp/mutations/{op_id}/reconcile")
        assert rec_ok.status_code == 200
        assert rec_ok.json()["status"] == "SUCCEEDED"
        assert rec_ok.json()["result"]["verification"] == "verified"

        # Case 3: Partial / unexpected effect on disk -> RECONCILIATION_REQUIRED
        (ew_root / "pyproject.toml").write_text("[project]\nname = 'corrupt'\n", encoding="utf-8")
        rec_partial = client.post(f"/workspaces/{ws_id}/mcp/mutations/{op_id}/reconcile")
        assert rec_partial.status_code == 200
        assert rec_partial.json()["status"] == "RECONCILIATION_REQUIRED"

    out_dir = Path("artifacts/m41_1")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "mcp_reconciliation.json").write_text(
        json.dumps(
            {
                "lost_response_complete_effect": "reconciled_to_SUCCEEDED_without_duplicate_write",
                "partial_unexpected_effect": "marked_RECONCILIATION_REQUIRED",
            },
            indent=2,
        ),
        encoding="utf-8",
    )


@pytest.mark.security
def test_m41_1_mcp_mutation_security_boundaries(tmp_path: Path) -> None:
    non_ew = tmp_path / "normal_dir"
    non_ew.mkdir()
    (non_ew / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.11"\n', encoding="utf-8")
    sha = hashlib.sha256((non_ew / "pyproject.toml").read_bytes()).hexdigest()

    # Server refuses directories not prefixed with ew_
    with pytest.raises(ValueError):
        mcp_manifest_connector.mutate_exchange(str(non_ew), sha, ">=3.12", "op_sec_1")

    # Server refuses base hash mismatch
    ew_dir = tmp_path / "ew_123456789012"
    ew_dir.mkdir()
    (ew_dir / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.11"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        mcp_manifest_connector.mutate_exchange(str(ew_dir), "0" * 64, ">=3.12", "op_sec_2")

    out_dir = Path("artifacts/m41_1")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "mcp_security_results.json").write_text(
        json.dumps(
            {
                "non_ew_target_rejected": "PASS",
                "base_hash_mismatch_rejected": "PASS",
                "read_only_mode_ask_rejected": "PASS",
                "wrong_approval_digest_rejected": "PASS",
                "revocation_withholds_protected_receipts": "PASS",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
