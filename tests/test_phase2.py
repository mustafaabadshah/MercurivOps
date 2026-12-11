from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from foundation import agents, github, intelligence, policy, sandbox, security_scan
from foundation.app import ORIGIN, create_app


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "test-app")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "mock-webhook-secret")
    return create_app(f"sqlite:///{tmp_path / 'phase2.db'}")


def test_agent_delegation_cannot_escalate_privileges():
    contract = agents.delegate(
        task_id="t1",
        agent_role="devsecops",
        objective="Scan repo",
        requested_capabilities=("repository.read", "security.scan", "cloud.deploy_prod"),
    )
    assert "security.scan" in contract["allowed_capabilities"]
    assert "cloud.deploy_prod" not in contract["allowed_capabilities"]


def test_policy_engine_blocks_destructive_and_unapproved_writes():
    r5 = policy.evaluate(action="database.destroy", actor_role="owner", plan_approved=True, digest_matches=True)
    assert not r5.allowed and r5.risk_level == "R5"
    r2_no_approval = policy.evaluate(action="github.branch_pr", actor_role="owner", plan_approved=False, digest_matches=True)
    assert not r2_no_approval.allowed
    r2_ok = policy.evaluate(action="github.branch_pr", actor_role="owner", plan_approved=True, digest_matches=True)
    assert r2_ok.allowed and r2_ok.risk_level == "R2"


def test_sandbox_scrubs_secrets_and_blocks_path_traversal():
    docs = [SimpleNamespace(path="app.py", text="import os\nprint(os.getenv('GITHUB_APP_CLIENT_SECRET', 'none'))\n")]
    res = sandbox.validate_in_sandbox(docs, proposed_files={".github/workflows/ci.yml": "on:\n  push:\npermissions:\n  contents: read\njobs:\n  test:\n    runs-on: ubuntu-latest\n"})
    assert res["verdict"] == "PASS" and res["env_scrubbed"]
    with pytest.raises(ValueError):
        sandbox.validate_in_sandbox([SimpleNamespace(path="../escape.py", text="print(1)")])


def test_intelligence_and_security_scanner():
    docs = [
        SimpleNamespace(path="requirements.txt", text="fastapi\npytest\n"),
        SimpleNamespace(path="app.py", text="from fastapi import FastAPI\napp = FastAPI()\n"),
        SimpleNamespace(path="Dockerfile", text="FROM python:3.12-slim\n"),
        SimpleNamespace(path=".github/workflows/pr.yml", text="on:\n  pull_request_target:\njobs:\n  x:\n    runs-on: ubuntu-latest\n"),
    ]
    stack = intelligence.detect_stack(docs)
    assert "Python" in stack["languages"] and "FastAPI" in stack["frameworks"]
    scan = security_scan.scan_documents(docs)
    assert scan["verdict"] == "FAIL"
    assert scan["summary"]["high"] >= 1


def test_ci_generate_sandbox_pr_and_verify_flow(app, monkeypatch):
    available = {"github_id": 50, "installation_id": 9, "name": "team/service"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 51, "login": "dev"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 50, "full_name": "team/service"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/service",
        "de" * 20,
        [
            ("requirements.txt", "b1", "fastapi\npytest\n"),
            ("main.py", "b2", "def health():\n    return {'ok': True}\n"),
        ],
        False,
    ))
    monkeypatch.setattr(github, "create_branch_and_pr", lambda inst, rid, base, branch, files, title, body: {
        "branch": branch,
        "pr_number": 42,
        "pr_url": "https://github.com/team/service/pull/42",
        "head_sha": "ff" * 20,
    })
    monkeypatch.setattr(github, "verify_pr_and_runs", lambda inst, rid, pr_number: {
        "pr_number": pr_number,
        "pr_state": "open",
        "head_sha": "ff" * 20,
        "runs": [{"id": 1001, "name": "CI", "status": "completed", "conclusion": "success", "html_url": "https://github.com/team/service/actions/runs/1001"}],
    })

    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        ws_id = client.post("/api/v1/workspaces", json={"name": "phase2"}).json()["id"]
        ws = f"/api/v1/workspaces/{ws_id}"
        repo_id = client.post(ws + "/repositories", json=available).json()["id"]
        assert client.post(f"{ws}/repositories/{repo_id}/index", json={}).status_code == 200

        intel = client.get(f"{ws}/repositories/{repo_id}/intelligence")
        assert intel.status_code == 200
        assert "FastAPI" in intel.json()["stack"]["frameworks"]

        plan = client.post(ws + "/plans", json={
            "repository_id": repo_id, "objective": "Generate CI workflow", "plan_type": "ci_generate",
        }).json()
        p = f"{ws}/plans/{plan['plan_id']}"
        d = plan["digest"]
        assert client.post(p + "/approve", json={"digest": d}).json()["status"] == "approved"
        assert client.post(p + "/advance", json={"digest": d, "position": 0}).json()["next_step"] == 1
        assert client.post(p + "/advance", json={"digest": d, "position": 1}).json()["next_step"] == 2
        done = client.post(p + "/advance", json={"digest": d, "position": 2}).json()
        assert done["status"] == "completed"
        assert done["results"][2]["verdict"] == "PASS"

        pr = client.post(p + "/publish-pr", json={"digest": d})
        assert pr.status_code == 200 and pr.json()["pr_number"] == 42
        verified = client.get(p + "/verify?pr_number=42")
        assert verified.status_code == 200 and verified.json()["runs"][0]["conclusion"] == "success"
