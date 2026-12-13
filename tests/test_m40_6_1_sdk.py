import hashlib
import hmac
import json
import os
from pathlib import Path

import httpx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from sqlalchemy import update
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as application
from foundation import github
from foundation.store import Project, ProjectSourceRecord, WorkspaceProviderKey
from services.local_agent.agent import LocalAgentClient


def register(client):
    assert client.post("/auth/register", json={
        "email": "sdk-completion@example.test", "password": "disposable-sdk-password",
    }).status_code == 201
    workspace = client.post("/workspaces", json={"name": "SDK completion"}).json()["id"]
    assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
    return workspace


def test_credential_proof_health_rotation_and_revoke(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    db_url = f"sqlite:///{tmp_path / 'proof.sqlite3'}"
    app = application.create_app(db_url)
    headers = {"Origin": application.ORIGIN}
    secrets = ("fixture-credential-one", "fixture-credential-two")
    manifest = '[project]\nrequires-python = ">=3.11"\n'

    def snapshot(secret):
        value = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        return json.dumps([{"path": "pyproject.toml", "text": manifest}, {"path": "manifest.proof", "text": value}])

    with TestClient(app, headers=headers) as client:
        workspace = register(client)
        base = f"/workspaces/{workspace}"
        foreign = client.post("/workspaces", json={"name": "Other workspace"}).json()["id"]
        assert client.put(f"/workspaces/{foreign}/model", json={"provider": "local"}).status_code == 200
        with app.state.database.begin() as db:
            db.add(Project(id="credential-project", workspace_id=workspace, name="Fixture", active_source_id="proof-source",
                           created_at=1, updated_at=1))
            db.flush()
            db.add(ProjectSourceRecord(
                id="proof-source", project_id="credential-project", workspace_id=workspace, source_type="git_repository",
                label="Fixture", provider="github", commit_sha="a" * 40, created_at=1, updated_at=1,
                snapshot_json=snapshot(secrets[0]),
            ))
        endpoint = base + "/connectors/instances/project-proof/credential-project"
        credentials = base + "/connectors/credentials/project-proof/credential-project"
        assert client.post(endpoint + "/connect").status_code == 422
        assert client.put(credentials.replace(workspace, foreign), json={"secret": secrets[0]}).status_code == 404
        assert client.put(credentials.replace("project-proof", "project-manifest"), json={"secret": secrets[0]}).status_code == 404
        ref = client.put(credentials, json={"secret": secrets[0]}).json()["credential_ref"]
        assert client.post(endpoint + "/connect", json={"credential_ref": "mvo-cred-" + "b" * 32}).status_code == 403
        config = {"credential_ref": ref}
        instance = client.post(endpoint + "/connect", json=config)
        assert instance.status_code == 200, instance.text
        body = {"connector_id": "project-proof", "instance_id": instance.json()["id"], "project_id": "credential-project",
                "capability_id": "project-proof.manifest.verify", "arguments": {}}
        invoke = base + "/connectors/invoke"
        receipt = client.post(invoke, json=body)
        assert receipt.status_code == 200
        assert receipt.json()["result"]["content_sha256"] == hashlib.sha256(manifest.encode()).hexdigest()
        healthy = client.get(endpoint + "/health").json()
        assert healthy["state"] == "CONNECTED" and healthy["evidence"]
        assert client.get(endpoint + "/health").json() == healthy
        clock = application.now
        with app.state.database.begin() as db:
            db.execute(update(ProjectSourceRecord).where(ProjectSourceRecord.id == "proof-source")
                       .values(snapshot_json=snapshot(secrets[1])))
        with monkeypatch.context() as later:
            later.setattr(application, "now", lambda: clock() + 31)
            degraded = client.get(endpoint + "/health").json()
            assert degraded["state"] == "DEGRADED" and degraded["last_success_at"] == healthy["checked_at"]
        assert client.put(credentials, json={"secret": secrets[1]}).json()["credential_ref"] == ref
        assert client.post(invoke, json=body).status_code == 404
        assert client.post(endpoint + "/connect", json=config).status_code == 200
        assert not any(secret in receipt.text or secret in client.get(base + "/audit").text for secret in secrets)
        with app.state.database() as db:
            stored = db.query(WorkspaceProviderKey).filter_by(workspace_id=workspace).one()
            assert all(secret not in stored.ciphertext for secret in secrets)
        cookies = dict(client.cookies)
    with TestClient(application.create_app(db_url), headers=headers, cookies=cookies) as restarted:
        after_restart = restarted.get(endpoint + "/health").json()
        assert after_restart["state"] == "CONNECTED"
        current = restarted.get(endpoint).json()["id"]
        assert restarted.post(invoke, json={**body, "instance_id": current}).status_code == 200
        assert restarted.put(credentials, json={"secret": None}).json()["configured"] is False
        revoked_health = restarted.get(endpoint + "/health").json()
        assert revoked_health["state"] == "REVOKED"
        assert restarted.post(invoke, json={**body, "instance_id": current}).status_code == 404
        assert restarted.post(endpoint + "/connect", json=config).status_code == 403
    capture = os.environ.get("MERCURIVOPS_M40_6_1_HEALTH_CAPTURE")
    if capture:
        Path(capture).write_text(json.dumps({
            "verified_connector_result": receipt.json()["result"], "initial_health": healthy,
            "after_freshness_deadline": degraded, "after_rotation_and_restart": after_restart,
            "revoked": revoked_health, "environment": "Synthetic workspace credential and local snapshot",
            "credential_absent_from_result_and_audit": True,
        }, indent=2), encoding="utf-8")


def test_scripted_agent_proposes_sdk_patch_and_owner_approves(tmp_path, monkeypatch):
    app = application.create_app(f"sqlite:///{tmp_path / 'sdk-patch.sqlite3'}")
    source = tmp_path / "approved"
    source.mkdir()
    file = source / "example.txt"
    file.write_bytes(b"before")
    with TestClient(app, headers={"Origin": application.ORIGIN}) as client:
        workspace = register(client)
        base = f"/workspaces/{workspace}"
        project = "sdk-patch-fixture"
        with app.state.database.begin() as db:
            db.add(Project(id=project, workspace_id=workspace, name="SDK patch fixture", created_at=1, updated_at=1))
        token = client.post(base + "/devices/enroll/start", json={"device_name": "SDK patch fixture"}).json()["enrollment_token"]
        worker = LocalAgentClient(api_url="http://testserver", state_file=tmp_path / "agent.json", http_client=client,
                                  allowed_roots=(source,), allow_execution=True)
        device = worker.enroll(workspace_id=workspace, enrollment_token=token)["device_id"]
        device_path = f"{base}/devices/{device}"
        assert client.get(f"{base}/connectors/instances/local-agent/{device}/health").json()["state"] == "STALE"
        grant = client.post(device_path + "/grants", json={"canonical_root": str(source), "project_id": project,
                            "capabilities": ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE"]}).json()["grant_id"]
        endpoint = device_path + "/operations"
        prep = client.post(endpoint, json={"operation_type": "create_exec_workspace", "grant_id": grant}).json()["operation_id"]
        worker.poll_once(include_env=False)
        assert client.get(f"{base}/connectors/instances/local-agent/{device}/health").json()["state"] == "CONNECTED"
        prepared = client.get(endpoint + "/" + prep).json()["result"]["result"]
        copy = Path(prepared["workspace_root"]) / file.name
        patch = {"workspace_operation_id": prep, "idempotency_key": "sdk-agent-case",
                 "edits": [{"path": file.name, "operation": "modify", "content": "after",
                            "expected_base_sha256": hashlib.sha256(b"before").hexdigest()}]}
        capability = "local-agent.workspace.patch"

        def call(name, identity, arguments):
            return AIMessage(content="", tool_calls=[{"name": name, "id": identity, "args": arguments}])

        class ReviewingModel(ScriptedToolChatModel):
            def _generate(self, messages, **kwargs):
                for message in messages:
                    if getattr(message, "tool_call_id", None) in {"discover", "inspect", "patch"}:
                        captured[message.tool_call_id] = json.loads(message.content)
                return super()._generate(messages, **kwargs)

        captured = {}
        script = ReviewingModel(script=[
            call("discover_connector_reads", "discover", {"connector_id": "local-agent", "objective": "Patch disposable workspace"}),
            call("inspect_connector_read", "inspect", {"capability_id": capability, "instance_id": device}),
            call("propose_connector_mutation", "patch", {"capability_id": capability, "instance_id": device, "arguments": patch}),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: script)
        agent = client.post(base + "/agent/run", json={"question": "Propose the approved fixture edit for review", "project_id": project})
        assert agent.status_code == 200, agent.text
        assert captured["patch"]["status"] == "blocked"
        assert copy.read_bytes() == b"before"
        agent = client.post(base + "/agent/run", json={"question": "Propose the approved fixture edit for review",
                                                       "project_id": project, "mode": "plan"})
        assert agent.status_code == 200, agent.text
        assert any(item["capability_id"] == capability and item["availability"] == "REQUIRES_APPROVAL"
                   for item in captured["discover"]["capabilities"])
        assert captured["inspect"]["operation"]["approval"] == "step"
        pending = captured["patch"]
        assert pending["status"] == "PENDING" and pending["result"] is None
        assert worker.poll_once(include_env=False)["processed"] == []
        assert copy.read_bytes() == b"before"
        approval = f"{endpoint}/{pending['operation_id']}/approve"
        assert client.post(approval, json={"operation_digest": "0" * 64}).status_code == 409
        assert client.post(approval, json={"operation_digest": pending["operation_digest"]}).status_code == 200
        worker.poll_once(include_env=False)
        sdk = base + "/connectors/invoke"
        body = {"connector_id": "local-agent", "instance_id": device, "project_id": project, "mode": "plan",
                "capability_id": capability, "arguments": patch}
        completed = client.post(sdk, json=body).json()
        assert completed["availability"] == "VERIFIED" and completed["operation_id"] == pending["operation_id"]
        assert completed["result"]["verification"]["post_hashes"][file.name] == hashlib.sha256(b"after").hexdigest()
        assert copy.read_bytes() == b"after" and file.read_bytes() == b"before"
        assert worker.poll_once(include_env=False)["processed"] == []
        changed = {**patch, "edits": [{**patch["edits"][0], "content": "conflicting"}]}
        assert client.post(sdk, json={**body, "arguments": changed}).status_code == 409
        assert client.post(sdk, json={**body, "mode": "ask"}).status_code == 403
        capture = os.environ.get("MERCURIVOPS_M40_6_1_AGENT_CAPTURE")
        if capture:
            Path(capture).write_text(json.dumps({
                "discovery": captured["discover"], "discovery_bytes": len(json.dumps(captured["discover"]).encode()),
                "preapproval": pending, "verified_result": completed, "original_source_unchanged": True,
                "context": "Actual Deep Agents runtime with scripted tool selection and a disposable Local Agent workspace",
            }, indent=2), encoding="utf-8")


def test_github_active_probe_normalizes_grant_and_rate_limit(monkeypatch):
    request = httpx.Request("GET", "https://api.github.com/fixture")
    for response, expected in [
        (httpx.Response(200, json={"repositories": [{"id": 7}]}, request=request), "CONNECTED"),
        (httpx.Response(200, json={"repositories": []}, request=request), "REVOKED"),
        (httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, request=request), "RATE_LIMITED"),
        (httpx.Response(401, request=request), "AUTHENTICATION_REQUIRED"),
    ]:
        monkeypatch.setattr(github.httpx, "get", lambda *_args, reply=response, **_kwargs: reply)
        assert github.probe_repository_grant(11, 7, "fixture-token") == expected
