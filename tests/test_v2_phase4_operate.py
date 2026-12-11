from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation import github
from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "test-app")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "mock-webhook-secret")
    return create_app(f"sqlite:///{tmp_path / 'v2_p4.db'}")


def test_v2_phase4_log_rca_runbook_and_retry_bounds(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/api/v1/auth/register", json={
            "email": "ops4@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "operate"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"

        rca = client.post(f"{ws}/operate/analyze-logs", json={
            "logs": "INFO starting\nERROR: OOMKilled token='ghp_1234567890abcdef1234567890abcdef1234'\n",
            "create_incident": True,
        })
        assert rca.status_code == 200, rca.text
        data = rca.json()
        assert data["severity"] == "HIGH" and "OOMKilled" in data["root_cause"]
        assert data["sample_errors"] == ["[redacted]"]
        inc_id = data["incident"]["id"]

        # Safe mode blocks mutating runbook, allows R0 collect_diagnostics
        assert client.put(f"{ws}/control", json={"kill_switch_state": "safe_mode", "max_autonomy": "L1"}).status_code == 200
        assert client.post(f"{ws}/incidents/{inc_id}/runbook", json={"runbook": "rollback_to_previous"}).status_code == 409
        assert client.post(f"{ws}/incidents/{inc_id}/runbook", json={"runbook": "collect_diagnostics"}).status_code == 200

        # Normal mode: remaining 2 attempts succeed, 4th attempt hits max_attempts=3 bound
        assert client.put(f"{ws}/control", json={"kill_switch_state": "normal", "max_autonomy": "L2"}).status_code == 200
        assert client.post(f"{ws}/incidents/{inc_id}/runbook", json={"runbook": "rollback_to_previous"}).status_code == 200
        assert client.post(f"{ws}/incidents/{inc_id}/runbook", json={"runbook": "collect_diagnostics"}).status_code == 200
        assert client.post(f"{ws}/incidents/{inc_id}/runbook", json={"runbook": "collect_diagnostics"}).status_code == 409


def test_v2_phase4_release_notes_and_smoke_check(app, monkeypatch):
    available = {"github_id": 95, "installation_id": 19, "name": "team/rel"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 96, "login": "rel"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 95, "full_name": "team/rel"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/rel", "12" * 20, [("requirements.txt", "b1", "fastapi\n")], False,
    ))
    monkeypatch.setattr(httpx, "get", lambda url, **_kw: httpx.Response(200, request=httpx.Request("GET", url)))

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "rel-ws"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(f"{ws}/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200

        rel = client.post(f"{ws}/operate/release-notes", json={"repository_id": repo_id, "version_tag": "v1.2.0"})
        assert rel.status_code == 200 and "v1.2.0" in rel.json()["markdown"]

        smoke = client.post(f"{ws}/operate/smoke-check", json={"url": "http://127.0.0.1:8100/api/v1/health"})
        assert smoke.status_code == 200 and smoke.json()["verdict"] == "PASS"

        # SSRF / plain HTTP external guard
        assert client.post(f"{ws}/operate/smoke-check", json={"url": "http://example.com/health"}).status_code == 422
