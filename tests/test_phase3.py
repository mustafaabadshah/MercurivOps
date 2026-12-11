import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return create_app(f"sqlite:///{tmp_path / 'phase3.db'}")


def _signup_and_workspace(client, name):
    assert client.post("/api/v1/auth/register", json={
        "email": f"{name}@example.test", "password": "a-local-test-password",
    }).status_code == 201
    ws = client.post("/api/v1/workspaces", json={"name": f"{name}-ws"})
    assert ws.status_code == 201
    return f"/api/v1/workspaces/{ws.json()['id']}"


def test_phase3_cloud_iac_deployments_and_rollback(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        ws = _signup_and_workspace(client, "cloudowner")
        # Reject secret-like strings in federated identity ref
        bad = client.post(f"{ws}/cloud/connections", json={
            "provider": "aws", "name": "bad", "identity_ref": "AKIA1234567890ABCDEF",
        })
        assert bad.status_code == 422

        for provider, ref, expected_hcl in (
            ("aws", "arn:aws:iam::123456789012:role/mercurivops", "aws_ecs_cluster"),
            ("azure", "tenant/client/sub", "azurerm_container_app"),
            ("gcp", "projects/1/locations/global/workloadIdentityPools/p", "google_cloud_run_v2_service"),
        ):
            conn = client.post(f"{ws}/cloud/connections", json={
                "provider": provider, "name": f"{provider}-staging", "identity_ref": ref,
            })
            assert conn.status_code == 201, conn.text
            dep = client.post(f"{ws}/deployments", json={
                "cloud_connection_id": conn.json()["id"],
                "environment": "staging",
                "service_name": "api",
                "artifact_ref": "ghcr.io/org/api:v1",
            })
            assert dep.status_code == 201, dep.text
            assert expected_hcl in dep.json()["iac_preview"]
            dep_id = dep.json()["id"]
            assert client.post(f"{ws}/deployments/{dep_id}/approve", json={}).json()["status"] == "approved"
            assert client.post(f"{ws}/deployments/{dep_id}/rollback", json={}).status_code == 409
            staged = next(item for item in client.get(f"{ws}/deployments").json() if item["id"] == dep_id)
            assert staged["status"] == "approved"
            assert client.post(f"{ws}/deployments/{dep_id}/cancel", json={}).json()["status"] == "cancelled"

        usage = client.get(f"{ws}/usage")
        assert usage.status_code == 200
        assert usage.json()["totals"]["cloud_iac_plan"] == 3


def test_phase3_automations_incidents_and_tenant_isolation(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        ws1 = _signup_and_workspace(client, "tenant1")
        rule = client.post(f"{ws1}/automations", json={
            "name": "Nightly audit", "trigger_type": "schedule", "action": "security_audit",
        })
        assert rule.status_code == 201
        inc = client.post(f"{ws1}/incidents", json={
            "title": "Production database latency spike", "severity": "CRITICAL", "source": "deployment_health",
        })
        assert inc.status_code == 201
        assert "Escalate" in inc.json()["remediation_plan"]

        client.cookies.clear()
        _signup_and_workspace(client, "tenant2")
        assert client.get(f"{ws1}/cloud/connections").status_code == 404
        assert client.get(f"{ws1}/deployments").status_code == 404
        assert client.get(f"{ws1}/automations").status_code == 404
        assert client.get(f"{ws1}/incidents").status_code == 404
        assert client.get(f"{ws1}/usage").status_code == 404


def test_phase3_negative_cases_and_state_guards(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        ws = _signup_and_workspace(client, "guards")
        # Invalid provider & missing connection
        assert client.post(f"{ws}/cloud/connections", json={
            "provider": "digitalocean", "name": "x", "identity_ref": "ref",
        }).status_code == 422
        assert client.post(f"{ws}/deployments", json={
            "cloud_connection_id": "0" * 32, "environment": "staging",
            "service_name": "api", "artifact_ref": "img:v1",
        }).status_code == 404
        # Double-approve must return 409
        conn = client.post(f"{ws}/cloud/connections", json={
            "provider": "aws", "name": "prod-aws", "identity_ref": "arn:aws:iam::111122223333:role/deploy",
        }).json()
        dep = client.post(f"{ws}/deployments", json={
            "cloud_connection_id": conn["id"], "environment": "production",
            "service_name": "web", "artifact_ref": "ghcr.io/org/web:v2",
        }).json()
        assert client.post(f"{ws}/deployments/{dep['id']}/approve", json={}).status_code == 200
        assert client.post(f"{ws}/deployments/{dep['id']}/approve", json={}).status_code == 409
        assert client.post(f"{ws}/deployments/{dep['id']}/rollback", json={}).status_code == 409
        assert client.post(f"{ws}/deployments/{dep['id']}/cancel", json={}).json()["status"] == "cancelled"
        assert client.post(f"{ws}/deployments/{dep['id']}/approve", json={}).status_code == 409
