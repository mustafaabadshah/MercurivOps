import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import update

from foundation import agents, tools, use_cases
from foundation.app import ORIGIN, create_app
from foundation.store import AuditEvent
from lab.scripts import fault_inject


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return create_app(f"sqlite:///{tmp_path / 'v2_p1_p2.db'}")


def test_v2_phase1_lab_and_75_use_case_registry(app):
    summary = use_cases.registry_summary()
    assert summary["counts"] == {"domains": 14, "core": 34, "stretch": 41, "total": 75}
    assert summary["gates"] == {"pass": 18, "merit": 34, "distinction": 44}

    sc = fault_inject.get_scenario("synthetic_secret_leak")
    assert sc["use_case"] == "SEC-03" and "ghp_" in sc["content"]

    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "v2@example.test", "password": "a-local-test-password",
        }).status_code == 201
        res = client.get("/api/v1/use-cases")
        assert res.status_code == 200 and res.json()["counts"]["total"] == 75
        tool_res = client.get("/api/v1/tools")
        assert tool_res.status_code == 200 and len(tool_res.json()["tools"]) == len(tools.TOOL_REGISTRY)


def test_v2_phase2_18_agents_tool_gateway_and_tamper_evident_audit(app):
    assert len(agents.SPECIALISTS) == 18
    dry = tools.invoke_tool("mercurivops.github.branch_pr", actor_role="owner", dry_run=True, plan_approved=False)
    assert dry["allowed"] and not dry["would_allow_execute"]
    blocked = tools.invoke_tool("mercurivops.github.branch_pr", actor_role="owner", dry_run=False, plan_approved=False)
    assert not blocked["allowed"]

    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "audit2@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "v2-core"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"

        # Trigger two auditable events via Kill Switch control updates
        assert client.put(f"{ws}/control", json={"kill_switch_state": "safe_mode", "max_autonomy": "L1"}).status_code == 200
        assert client.put(f"{ws}/control", json={"kill_switch_state": "normal", "max_autonomy": "L2"}).status_code == 200

        verified = client.get(f"{ws}/audit/verify")
        assert verified.status_code == 200
        assert verified.json()["valid"] is True and verified.json()["checked"] == 2

        # Evaluation suite (AGT-01..AGT-06)
        ev = client.get(f"{ws}/evaluations/run")
        assert ev.status_code == 200
        assert ev.json()["verdict"] == "PASS" and ev.json()["policy_violations"] == 0

        # Tamper with an AuditEvent row directly in DB -> verify_audit_chain must detect tampering!
        with app.state.database() as db:
            db.execute(update(AuditEvent).where(AuditEvent.workspace_id == ws_id).values(detail="tampered"))
            db.commit()
        tampered = client.get(f"{ws}/audit/verify")
        assert tampered.status_code == 200 and tampered.json()["valid"] is False
