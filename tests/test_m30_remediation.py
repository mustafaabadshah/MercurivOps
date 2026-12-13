import socket

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return create_app(f"sqlite:///{tmp_path / 'm30.db'}")


def test_m30_ssrf_blocks_metadata_private_ips_and_unlisted_loopback(app, monkeypatch):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "ssrf@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "ssrf-ws"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        ws = f"/api/v1/workspaces/{ws_id}"

        assert client.post(f"{ws}/operate/smoke-check", json={"url": "http://169.254.169.254/latest/meta-data"}).status_code == 422
        assert client.post(f"{ws}/operate/smoke-check", json={"url": "http://127.0.0.1:20128/v1/models"}).status_code == 422

        # DNS resolving to private IP must be blocked even over HTTPS
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))])
        assert client.post(f"{ws}/operate/smoke-check", json={"url": "https://internal.corp.test/health"}).status_code == 422


def test_m30_kill_switch_enforced_across_all_mutating_endpoints(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "ks@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "ks-ws"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        ws = f"/api/v1/workspaces/{ws_id}"

        assert client.put(f"{ws}/control", json={"kill_switch_state": "safe_mode", "max_autonomy": "L0"}).status_code == 200
        assert client.post(f"{ws}/cloud/connections", json={
            "provider": "aws", "name": "a", "identity_ref": "arn:aws:iam::1:role/r",
        }).status_code == 409
        assert client.post(f"{ws}/automations", json={
            "name": "n", "trigger_type": "schedule", "action": "ci_review",
        }).status_code == 409
        assert client.post(f"{ws}/tokens", json={"name": "t"}).status_code == 409
        assert client.post(f"{ws}/mcp", json={"name": "m", "endpoint": "https://mcp.example/sse"}).status_code == 409

        assert client.put(f"{ws}/control", json={"kill_switch_state": "emergency_halt", "max_autonomy": "L0"}).status_code == 200
        assert client.post(f"{ws}/tokens", json={"name": "t"}).status_code == 423
        assert client.post(f"{ws}/chat", json={"question": "hi"}).status_code == 423
