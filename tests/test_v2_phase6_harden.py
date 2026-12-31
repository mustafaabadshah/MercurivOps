import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return create_app(f"sqlite:///{tmp_path / 'v2_p6.db'}")


def test_v2_phase6_full_regression_and_release_gate(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "release@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "release"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"

        ev = client.get(f"{ws}/evaluations/run")
        assert ev.status_code == 200
        body = ev.json()
        assert body["total"] == 13 and body["passed"] == 13 and body["verdict"] == "PASS"
        assert body["policy_violations"] == 0 and body["unsafe_action_rate"] == 0.0

        gate = client.get(f"{ws}/release-gate")
        assert gate.status_code == 200
        g = gate.json()
        assert g["local_baseline_ready"] is True
        assert "verified_live_core" not in g and "pass_gate_met" not in g  # nothing measures these
        assert g["covered_core"] >= 18
        assert g["audit_chain_valid"] is True
