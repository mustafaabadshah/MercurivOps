from urllib.parse import parse_qs, urlsplit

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
    return create_app(f"sqlite:///{tmp_path / 'v2_p5.db'}")


def test_v2_phase5_secure_db_finops_runbook_and_agent_runs(app, monkeypatch):
    available = {"github_id": 99, "installation_id": 21, "name": "team/prod"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 100, "login": "secops"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 99, "full_name": "team/prod"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/prod",
        "56" * 20,
        [
            (".github/workflows/ci.yml", "b1", "on:\n  pull_request_target:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"),
            ("Dockerfile", "b2", "FROM python:latest\nCMD ['python', 'app.py']\n"),
            ("deploy/k8s.yaml", "b3", "kind: Deployment\nspec:\n  replicas: 5\n"),
        ],
        False,
    ))

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "p5-sec"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(f"{ws}/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200

        # Chat records AgentRun (Phase 2 fix)
        assert client.post(f"{ws}/chat", json={"question": "Summarize"}).status_code == 200
        runs = client.get(f"{ws}/agent-runs")
        assert runs.status_code == 200 and len(runs.json()) >= 1

        # SEC-02 / SEC-03 remediation
        sec = client.post(f"{ws}/repositories/{repo_id}/secure/remediate", json={})
        assert sec.status_code == 200
        assert "Dockerfile" in sec.json()["proposed_files"]
        assert ".github/workflows/ci.yml" in sec.json()["proposed_files"]

        # DB-01 backup restore verification
        bak = client.post(f"{ws}/database/verify-backup", json={})
        assert bak.status_code == 200 and bak.json()["verdict"] == "PASS"

        # FIN-01 / FIN-02 analysis
        fin = client.get(f"{ws}/finops/analyze")
        assert fin.status_code == 200 and any("replica count (5)" in r for r in fin.json()["recommendations"])

        # DOC-01 living runbook
        doc = client.post(f"{ws}/repositories/{repo_id}/runbook", json={})
        assert doc.status_code == 200 and "Living Runbook" in doc.json()["markdown"]
