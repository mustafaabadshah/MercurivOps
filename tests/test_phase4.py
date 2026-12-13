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
    return create_app(f"sqlite:///{tmp_path / 'phase4.db'}")


def test_phase4_readiness_headers_and_evaluations(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        ready = client.get("/api/v1/ready")
        assert ready.status_code == 200 and ready.json() == {"status": "ready"}
        assert ready.headers["x-frame-options"] == "DENY"
        assert ready.headers["referrer-policy"] == "no-referrer"
        assert "x-request-id" in ready.headers

        assert client.post("/api/v1/auth/register", json={
            "email": "eval@example.test", "password": "a-local-test-password",
        }).status_code == 201
        ws_id = client.post("/api/v1/workspaces", json={"name": "eval-ws"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        eval_res = client.get(f"/api/v1/workspaces/{ws_id}/evaluations/run")
        assert eval_res.status_code == 200
        body = eval_res.json()
        assert body["verdict"] == "PASS" and body["pass_rate"] == 100.0


def test_phase4_audit_trail_and_isolation(app, monkeypatch):
    available = {"github_id": 77, "installation_id": 11, "name": "team/audit"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 78, "login": "auditor"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 77, "full_name": "team/audit"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: ("team/audit", "ab" * 20, [("README.md", "b1", "hi")], False))

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "audit-ws"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(f"{ws}/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200
        plan = client.post(f"{ws}/plans", json={
            "repository_id": repo_id, "objective": "Audit", "plan_type": "ci_review",
        }).json()
        assert client.post(f"{ws}/plans/{plan['plan_id']}/approve", json={"digest": plan["digest"]}).status_code == 200

        audit = client.get(f"{ws}/audit")
        assert audit.status_code == 200
        assert any(item["action"] == "plan.approve" and item["target"] == plan["plan_id"] for item in audit.json())

        client.cookies.clear()
        assert client.post("/api/v1/auth/register", json={
            "email": "other@example.test", "password": "a-local-test-password",
        }).status_code == 201
        assert client.get(f"{ws}/audit").status_code == 404
        assert client.get(f"{ws}/evaluations/run").status_code == 404


def test_kill_switch_safe_mode_and_gitops_plan(app, monkeypatch):
    available = {"github_id": 88, "installation_id": 12, "name": "team/gitops"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 89, "login": "ops"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 88, "full_name": "team/gitops"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/gitops", "cd" * 20, [("requirements.txt", "b1", "fastapi\n")], False,
    ))

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "gitops-ws"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(f"{ws}/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200

        # Draft and complete a GitOps plan (K8s + Argo CD + OpenTofu)
        plan = client.post(f"{ws}/plans", json={
            "repository_id": repo_id, "objective": "Deploy via GitOps", "plan_type": "gitops_deploy",
        }).json()
        p = f"{ws}/plans/{plan['plan_id']}"
        d = plan["digest"]
        assert client.post(f"{p}/approve", json={"digest": d}).status_code == 200
        assert client.post(f"{p}/advance", json={"digest": d, "position": 0}).status_code == 200
        assert client.post(f"{p}/advance", json={"digest": d, "position": 1}).status_code == 200
        done = client.post(f"{p}/advance", json={"digest": d, "position": 2}).json()
        assert done["status"] == "completed"
        assert "infra/tofu/main.tf" in done["results"][2]["proposed_files"]

        # Safe Mode allows chat (read-only) but blocks PR publishing
        assert client.put(f"{ws}/control", json={"kill_switch_state": "safe_mode", "max_autonomy": "L1"}).status_code == 200
        assert client.post(f"{p}/publish-pr", json={"digest": d}).status_code == 409

        # Emergency Halt blocks even chat (423 Locked)
        assert client.put(f"{ws}/control", json={"kill_switch_state": "emergency_halt", "max_autonomy": "L0"}).status_code == 200
        assert client.post(f"{ws}/chat", json={"question": "Check status"}).status_code == 423
