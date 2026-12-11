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
    return create_app(f"sqlite:///{tmp_path / 'v2_p3.db'}")


def test_v2_phase3_ci_autofix_iac_review_and_k8s_remediate(app, monkeypatch):
    available = {"github_id": 91, "installation_id": 15, "name": "team/lab-app"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 92, "login": "devops"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 91, "full_name": "team/lab-app"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/lab-app",
        "ef" * 20,
        [
            (".github/workflows/ci.yml", "b1", "name: CI\non:\n  pull_request_target:\njobs:\n  test:\n    runs-on: ubuntu-latest\n"),
            ("infra/main.tf", "b2", 'resource "aws_security_group" "open" { cidr_blocks = ["0.0.0.0/0"] }\n'),
            ("deploy/k8s.yaml", "b3", "apiVersion: apps/v1\nkind: Deployment\nspec:\n  template:\n    spec:\n      containers:\n        - name: api\n          image: ghcr.io/org/api:broken\n          resources:\n            limits:\n              memory: 128Mi\n"),
        ],
        False,
    ))

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "p3-build"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(f"{ws}/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200

        # 1. Read-only /diagnose checks for CI, IaC, K8s
        d_ci = client.post(f"{ws}/repositories/{repo_id}/diagnose", json={"domain": "ci", "symptom": "lint failed"})
        assert d_ci.status_code == 200 and ".github/workflows/ci.yml" in d_ci.json()["proposed_files"]
        d_iac = client.post(f"{ws}/repositories/{repo_id}/diagnose", json={"domain": "iac"})
        assert d_iac.status_code == 200 and d_iac.json()["risk_score"] == "HIGH"
        d_k8s = client.post(f"{ws}/repositories/{repo_id}/diagnose", json={"domain": "k8s", "symptom": "ImagePullBackOff OOMKilled"})
        assert d_k8s.status_code == 200
        patched_k8s = d_k8s.json()["proposed_files"]["deploy/k8s.yaml"]
        assert ":v1.0.0" in patched_k8s and "512Mi" in patched_k8s

        # 2. Full governed plan execution for ci_autofix & k8s_remediate & iac_review
        for plan_type, steps_count in (("ci_autofix", 3), ("k8s_remediate", 3), ("iac_review", 2)):
            plan = client.post(f"{ws}/plans", json={
                "repository_id": repo_id, "objective": f"Run {plan_type}", "plan_type": plan_type,
            }).json()
            p = f"{ws}/plans/{plan['plan_id']}"
            d = plan["digest"]
            assert client.post(f"{p}/approve", json={"digest": d}).status_code == 200
            for pos in range(steps_count):
                step_res = client.post(f"{p}/advance", json={"digest": d, "position": pos})
                assert step_res.status_code == 200, step_res.text
            assert step_res.json()["status"] == "completed"
