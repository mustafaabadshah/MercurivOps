import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return create_app(f"sqlite:///{tmp_path / 'phase5.db'}")


def test_phase5_api_token_auth_scoping_and_revocation(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "sdk@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws1 = client.post("/api/v1/workspaces", json={"name": "primary"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws1}/model", json={"provider": "local"}).status_code == 200
        ws2 = client.post("/api/v1/workspaces", json={"name": "secondary"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws2}/model", json={"provider": "local"}).status_code == 200

        created = client.post(f"/api/v1/workspaces/{ws1}/tokens", json={"name": "cli-token"})
        assert created.status_code == 201, created.text
        tok_id = created.json()["id"]
        raw_token = created.json()["token"]
        assert raw_token.startswith("mvops_")

        # Use Bearer token in a fresh client with no cookies
        with TestClient(app) as sdk_client:
            auth_headers = {"Authorization": f"Bearer {raw_token}"}
            assert sdk_client.get(f"/api/v1/workspaces/{ws1}/overview", headers=auth_headers).status_code == 200
            assert sdk_client.get(f"/api/v1/workspaces/{ws1}/evaluations/run", headers=auth_headers).status_code == 200
            # Scoped token cannot access a different workspace
            assert sdk_client.get(f"/api/v1/workspaces/{ws2}/overview", headers=auth_headers).status_code == 404
            assert sdk_client.post(f"/api/v1/workspaces/{ws1}/tokens", headers=auth_headers,
                                   json={"name": "nested-token"}).status_code == 403
            assert sdk_client.post(f"/workspaces/{ws1}/devices/enroll/start", headers=auth_headers,
                                   json={"device_name": "forbidden"}).status_code == 403
            assert sdk_client.post(f"/api/v1/workspaces/{ws1}/chat", headers=auth_headers,
                                   json={"question": "Review CI", "mode": "execute"}).status_code == 403

        read_only = client.post(f"/api/v1/workspaces/{ws1}/tokens", json={"name": "read-token", "scopes": ["read"]})
        limited = {"Authorization": f"Bearer {read_only.json()['token']}"}
        assert client.get(f"/api/v1/workspaces/{ws1}/overview", headers=limited).status_code == 200
        assert client.get(f"/api/v1/workspaces/{ws1}/evaluations/run", headers=limited).status_code == 403
        assert client.post(f"/api/v1/workspaces/{ws1}/chat", headers=limited,
                           json={"question": "Review CI"}).status_code == 403
        assert client.post(f"/api/v1/workspaces/{ws1}/tokens",
                           json={"name": "invalid", "scopes": ["admin"]}).status_code == 422

        assert client.post(f"/api/v1/workspaces/{ws1}/tokens/{tok_id}/revoke", json={}).status_code == 200
        with TestClient(app) as sdk_client:
            assert sdk_client.get(
                f"/api/v1/workspaces/{ws1}/overview",
                headers={"Authorization": f"Bearer {raw_token}"},
            ).status_code == 401


def test_phase5_mcp_sanitization_and_ecosystem_adapters(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "eco@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "eco"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        bad_mcp = client.post(f"/api/v1/workspaces/{ws_id}/mcp", json={
            "name": "bad", "endpoint": "ftp://user:pass@bad.example", "capabilities": ["repository.read"],
        })
        assert bad_mcp.status_code == 422

        mcp = client.post(f"/api/v1/workspaces/{ws_id}/mcp", json={
            "name": "docs-mcp",
            "endpoint": "https://mcp.example.test/sse",
            "capabilities": ["repository.read", "cloud.deploy_prod"],
        })
        assert mcp.status_code == 201, mcp.text
        assert mcp.json()["allowed_capabilities"] == ["repository.read"]

        adapters = client.get("/api/v1/ecosystem/adapters")
        assert adapters.status_code == 200
        ids = {a["id"] for a in adapters.json()["adapters"]}
        assert {"gitlab", "bitbucket", "jenkins", "kubernetes", "oidc_sso"} <= ids
