import base64
import hashlib
import hmac
import json
import os
import secrets
from contextlib import contextmanager
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import github, local_vault, models
from foundation.agent_runtime import runtime as agent_runtime
from foundation.app import ORIGIN, create_app
from foundation.store import Repository, Session, Workspace
from tests.m41_chat_fixture import ScriptedReplyChatModel


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "test-app")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "mock-webhook-secret")
    monkeypatch.delenv("MERCURIVOPS_OPENAI_MODEL", raising=False)
    return create_app(f"sqlite:///{tmp_path / 'test.db'}")


def signup(client, name):
    credentials = {"email": f"{name}@example.test", "password": "a-local-test-password"}
    response = client.post("/auth/register", json=credentials)
    assert response.status_code == 201, response.text
    return credentials


def create_workspace(client):
    response = client.post("/workspaces", json={"name": "engineering"})
    assert response.status_code == 201, response.text
    path = "/workspaces/" + response.json()["id"]
    # Controlled milestone fixtures explicitly choose evidence mode; product defaults do not.
    assert client.put(path + "/model", json={"provider": "local"}).status_code == 200
    return path


def test_sessions_and_workspace_isolation(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as owner:
        credentials = signup(owner, "owner")
        workspace = create_workspace(owner)
        first = owner.get("/workspaces").json()[0]
        assert first["role"] == "owner"
        assert owner.post("/workspaces", json={
            "name": "secondary", "organization_id": first["organization_id"],
        }).status_code == 201
        owner.cookies.clear()
        signup(owner, "other")
        assert owner.get("/workspaces").json() == []
        assert owner.post("/workspaces", json={
            "name": "forbidden", "organization_id": first["organization_id"],
        }).status_code == 404
        assert owner.get(workspace + "/repositories").status_code == 404
        assert owner.post(workspace + "/model", json={"key": "sk-test-workspace-fake-key"}).status_code == 404
        assert owner.post(workspace + "/chat", json={"question": "Check CI"}).status_code == 404
        assert owner.post("/auth/login", json=credentials).status_code == 200
        assert owner.post(workspace + "/model", headers={"Origin": "https://example.test"},
                          json={"key": "sk-test-workspace-fake-key"}).status_code == 403
        assert owner.post("/auth/logout", json={}).status_code == 200
        assert owner.get("/me").status_code == 401


def test_postgresql_schema_and_workspace():
    url = os.getenv("MERCURIVOPS_TEST_POSTGRES")
    if not url:
        pytest.skip("PostgreSQL integration URL is unavailable.")
    with TestClient(create_app(url), headers={"Origin": ORIGIN}) as client:
        signup(client, secrets.token_hex(8))
        workspace = create_workspace(client)
        assert client.get(workspace + "/repositories").json() == []


def test_model_key_is_encrypted_and_chat_stream_persists(app, monkeypatch):
    key = "sk-test-workspace-fake-key"
    scripted = ScriptedReplyChatModel(answer="Checking the workflow.")
    built = []

    def builder(*, provider="local", model=None, api_key=None, **_options):
        built.append({"provider": provider, "model": model, "api_key": api_key})
        return scripted

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", builder)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "owner")
        workspace = create_workspace(client)
        assert client.post(workspace + "/model", json={"key": key}).json() == {"byok": True}
        assert client.put(workspace + "/model", json={"provider": "openai", "model": "fixture-model"}).status_code == 200
        with app.state.database() as db:
            assert key not in db.scalar(select(Workspace.model_key))
        result = client.post(workspace + "/chat", json={"question": "Review CI"})
        assert result.status_code == 200
        assert 'event: done' in result.text and key not in result.text
        assert built == [{"provider": "openai", "model": "fixture-model", "api_key": key}]
        assert [entry["question"] for entry in scripted.record] == ["Review CI"]
        assert client.get(workspace + "/chat").json()[-1]["content"] == "Checking the workflow."


def test_github_grant_index_webhook_and_replay(app, monkeypatch):
    repo = {"id": 12, "full_name": "team/example"}
    available = {"github_id": 12, "installation_id": 3, "name": "team/example"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-github-user-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 13, "login": "octocat"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([repo]))
    cached_versions = []

    def snapshot(_installation, _repo, cached):
        cached_versions.append(cached)
        return "team/example", "ac" * 20, [(".github/workflows/ci.yml", "blob", "name: CI")], False

    monkeypatch.setattr(github, "snapshot", snapshot)
    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        callback = f"/auth/github/callback?code=fixture&state={state}"
        assert client.get(callback).status_code == 307
        assert client.get(callback).status_code == 400
        with app.state.database() as db:
            assert db.scalar(select(Session.github_token)) != "mock-github-user-token"
        workspace = create_workspace(client)
        assert client.get("/github/repositories").json() == [available]
        assert client.post(workspace + "/repositories", json={**available, "github_id": 99}).status_code == 404
        response = client.post(workspace + "/repositories", json=available)
        assert response.status_code == 201, response.text
        repo_id = response.json()["id"]
        index = f"{workspace}/repositories/{repo_id}/index"
        assert client.post(index, json={}).status_code == 200
        assert client.post(index, json={}).status_code == 200
        assert cached_versions[1][".github/workflows/ci.yml"][0] == "blob"
        catalog = client.get(workspace + "/connectors/catalog").json()
        github_definition = next(connector for connector in catalog if connector["connector_id"] == "github")
        assert github_definition["operations"][0]["input_schema"]["additionalProperties"] is False
        inventory = f"{workspace}/connectors/github/{repo_id}/inventory"
        assert client.get(inventory).json() == {
            "commit": "ac" * 20, "indexed_files": 1, "coverage_partial": False,
            "paths": [".github/workflows/ci.yml"],
        }
        assert client.get(inventory + "?limit=41").status_code == 422
        body = {"repository_id": repo_id, "question": "Review CI workflow"}
        result = client.post(workspace + "/chat", json=body)
        assert ".github/workflows/ci.yml" in result.text and "event: done" in result.text
        draft_response = client.post(workspace + "/plans", json={
            "repository_id": repo_id, "objective": "Review CI workflow",
        })
        assert draft_response.status_code == 201, draft_response.text
        plan = draft_response.json()
        plan_path = f"{workspace}/plans/{plan['plan_id']}"
        digest = {"digest": plan["digest"]}
        assert client.post(plan_path + "/advance", json={**digest, "position": 0}).status_code == 409
        assert client.post(plan_path + "/approve", json={"digest": "0" * 64}).status_code == 409
        assert client.post(plan_path + "/approve", json=digest).json()["status"] == "approved"
        assert client.post(plan_path + "/approve", json=digest).status_code == 409
        assert client.post(plan_path + "/advance", json={**digest, "position": 1}).status_code == 409
        first_step = client.post(plan_path + "/advance", json={**digest, "position": 0})
        assert first_step.status_code == 200, first_step.text
        assert first_step.json()["results"][0]["workflows"] == [".github/workflows/ci.yml"]
        assert client.post(plan_path + "/advance", json={**digest, "position": 0}).status_code == 409
        listing = client.get(f"{workspace}/repositories/{repo_id}/plans").json()
        assert listing[0]["next_step"] == 1

        next_step = client.post(plan_path + "/advance", json={**digest, "position": 1})
        assert next_step.status_code == 200, next_step.text
        assert next_step.json()["status"] == "completed"
        assert len(next_step.json()["results"]) == 2
        pending = client.post(workspace + "/plans", json={
            "repository_id": repo_id, "objective": "Second CI review",
        }).json()
        pending_path = f"{workspace}/plans/{pending['plan_id']}"
        pending_digest = {"digest": pending["digest"]}
        assert client.post(pending_path + "/approve", json=pending_digest).status_code == 200

        payload = json.dumps({"installation": {"id": 3}, "repository": {"id": 12}}).encode()
        mac = hmac.new(b"mock-webhook-secret", payload, hashlib.sha256).hexdigest()
        headers = {"x-github-event": "push", "x-github-delivery": "push-1", "x-hub-signature-256": f"sha256={mac}"}
        assert client.post("/webhooks/github", content=payload).status_code == 403
        assert client.post("/webhooks/github", content=payload, headers=headers).json() == {"accepted": True}
        assert client.get(inventory).status_code == 409
        assert client.post(workspace + "/chat", json=body).status_code == 409
        assert client.post(pending_path + "/advance", json={**pending_digest, "position": 0}).status_code == 409
        assert client.post(index, json={}).status_code == 200
        assert client.post("/webhooks/github", content=payload, headers=headers).json() == {"duplicate": True}
        assert client.post(workspace + "/chat", json=body).status_code == 200
        # A refresh can publish different index coverage at the same commit.
        assert client.post(pending_path + "/advance", json={**pending_digest, "position": 0}).status_code == 409
        monkeypatch.setattr(github, "paged", lambda *_args: iter([]))
        assert client.get(inventory).status_code == 404
        assert client.post(workspace + "/chat", json=body).status_code == 404
        assert client.get(f"{workspace}/repositories/{repo_id}/plans").status_code == 404


def test_symbol_names_improve_repository_retrieval():
    from types import SimpleNamespace

    docs = [
        SimpleNamespace(path="a.md", text="DeployService DeployService DeployService"),
        SimpleNamespace(path="runner.py", text="class DeployService:\n    pass\n"),
    ]
    evidence = models.retrieve("Inspect DeployService", docs, limit=1)
    assert evidence[0]["path"] == "runner.py"
    assert evidence[0]["symbols"] == ("DeployService",)


def test_github_connector_persists_and_enforces_revocation(app, tmp_path, monkeypatch):
    discovered = {"github_id": 42, "installation_id": 7, "name": "example/project"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "fixture-github-user-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 17, "login": "connector-owner"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([discovered]))

    def active_grant(*_args):
        return iter([{"id": discovered["github_id"]}])

    monkeypatch.setattr(github, "paged", active_grant)
    monkeypatch.setattr(github, "snapshot", lambda *_: (
        "example/project", "a" * 40, [("README.md", "blob-sha", "Example")], False,
    ))
    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        start = client.get("/auth/github")
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=fixture&state={state}").status_code == 307
        workspace = create_workspace(client)
        other_workspace = create_workspace(client)
        repo_id = client.post(workspace + "/repositories", json=discovered).json()["id"]
        path = f"{workspace}/connectors/github/{repo_id}"
        assert client.post(f"{other_workspace}/connectors/github/{repo_id}/connect").status_code == 404
        assert client.post(path + "/connect", headers={"Origin": "https://invalid.test"}).status_code == 403
        connect = client.post(path + "/connect")
        assert connect.status_code == 200, connect.text
        connector_id = connect.json()["id"]
        assert connect.json()["status"] == "active"
        assert connect.json()["last_success_at"] is None
        assert connect.json()["capabilities"] == []
        assert "fixture-github-user-token" not in connect.text
        assert client.post(f"{workspace}/repositories/{repo_id}/index", json={}).status_code == 200
        assert client.get(path + "/inventory").status_code == 200
        cookies = dict(client.cookies)

    restarted = create_app(f"sqlite:///{tmp_path / 'test.db'}")
    with TestClient(restarted, headers={"Origin": ORIGIN}, cookies=cookies) as client:
        saved = client.get(workspace + "/connectors/instances").json()
        assert len(saved) == 1 and saved[0]["id"] == connector_id
        assert saved[0]["last_success_at"] is not None
        assert saved[0]["capabilities"] == ["github.snapshot.inventory"]
        assert client.get(other_workspace + "/connectors/instances").json() == []
        assert client.post(f"{other_workspace}/connectors/github/{repo_id}/revoke").status_code == 404

        def revoke_during_grant(*_args):
            revoked = client.post(path + "/revoke").json()
            assert revoked["status"] == "revoked" and revoked["capabilities"] == []
            return active_grant()

        monkeypatch.setattr(github, "paged", revoke_during_grant)
        assert client.get(path + "/inventory").status_code == 409

        def unexpected_grant(*_args):
            raise AssertionError("Revoked inventory was allowed to reach the provider check")

        monkeypatch.setattr(github, "paged", unexpected_grant)
        assert client.get(path + "/inventory").status_code == 403
        assert client.post(path + "/revoke").json()["status"] == "revoked"

        monkeypatch.setattr(github, "paged", lambda *_args: iter([]))
        assert client.post(path + "/connect").status_code == 404
        assert client.get(workspace + "/connectors/instances").json()[0]["status"] == "revoked"

        monkeypatch.setattr(github, "paged", active_grant)
        restored = client.post(path + "/connect").json()
        assert restored["id"] == connector_id and restored["status"] == "active"
        assert restored["last_success_at"] is None
        assert client.get(path + "/inventory").status_code == 200
        actions = [event["action"] for event in client.get(workspace + "/audit").json()]
        assert actions.count("connector.github.connect") == 2
        assert actions.count("connector.github.revoke") == 1
        assert actions.count("github.snapshot.inventory") == 2
        assert client.get(workspace + "/audit/verify").json()["valid"] is True

        with restarted.state.database.begin() as db:
            db.get(Repository, repo_id).installation_id = 8
        obsolete = client.get(workspace + "/connectors/instances").json()[0]
        assert obsolete["status"] == "reconnect_required" and obsolete["capabilities"] == []
        assert client.get(path + "/inventory").status_code == 409

        def replacement_grant(grant_path, _token, _key):
            assert grant_path == "/user/installations/8/repositories"
            return active_grant()

        monkeypatch.setattr(github, "paged", replacement_grant)
        for _ in range(2):
            connected = client.post(path + "/connect")
            assert connected.status_code == 200, connected.text
            assert connected.json()["id"] == connector_id
        assert len(client.get(workspace + "/connectors/instances").json()) == 1


def test_snapshot_limits_files_and_reuses_unchanged_blobs(monkeypatch):
    monkeypatch.setattr(github, "installation_token", lambda *_args: "fixture-token")
    root = "/repos/team/example"
    fixture = {
        "/repositories/12": {"full_name": "team/example", "default_branch": "main"},
        root + "/commits/main": {"sha": "pinned", "commit": {"tree": {"sha": "root"}}},
        root + "/git/trees/root?recursive=1": {"tree": [
            {"path": "README.md", "sha": "unchanged", "mode": "100644", "type": "blob", "size": 8},
            {"path": ".env", "sha": "skip", "mode": "100644", "type": "blob", "size": 10},
            {"path": "unsafe.py", "sha": "changed", "mode": "100644", "type": "blob", "size": 40},
        ]},
        root + "/git/blobs/changed": {"content": base64.b64encode(b"token = 'fixture-secret'").decode()},
    }
    monkeypatch.setattr(github, "api", lambda path, _token: fixture[path])
    assert github.snapshot(3, 12, {"README.md": ("unchanged", "Example")}) == (
        "team/example", "pinned", [("README.md", "unchanged", "Example")], True,
    )


def test_openai_adapter_parses_stream_without_exposing_key(monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_OPENAI_MODEL", "fixture-model")
    original_client = httpx.Client

    def respond(request):
        assert request.headers["authorization"] == "Bearer mock-key"
        payload = json.loads(request.content)
        assert payload["stream"] and "README.md" in payload["messages"][-1]["content"]
        return httpx.Response(200, text=(
            'data: {"choices":[{"delta":{"content":"Read README.md."}}]}\n\n'
            "data: [DONE]\n\n"
        ))

    def stream(method, url, **kwargs):
        client = original_client(transport=httpx.MockTransport(respond))
        return client.stream(method, url, **kwargs)

    monkeypatch.setattr(httpx, "stream", stream)
    assert list(models.stream_model("Review", [], [{"path": "README.md"}], "mock-key")) == ["Read README.md."]


def test_provider_switching_keeps_keys_separate(app, monkeypatch):
    calls = []

    def builder(*, provider="local", model=None, api_key=None, **_options):
        calls.append((api_key, {"provider": provider, "model": model}))
        return ScriptedReplyChatModel(answer="Review complete.")

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", builder)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "owner")
        workspace = create_workspace(client)
        path = workspace + "/model"
        assert client.put(path, headers={"Origin": "https://untrusted.test"},
                          json={"provider": "groq", "model": "example"}).status_code == 403
        for provider in ("groq", "openai"):
            key = f"fixture-secret-{provider}"
            result = client.put(path, json={"provider": provider, "model": "fixture-model", "key": key})
            assert result.status_code == 200, result.text
            assert result.json()["provider"] == provider and key not in result.text
            assert "event: done" in client.post(workspace + "/chat", json={"question": "Review CI"}).text
        assert client.put(path, json={"provider": "groq", "model": "different-model"}).status_code == 200
        assert "event: done" in client.post(workspace + "/chat", json={"question": "Review again"}).text
        assert calls == [
            ("fixture-secret-groq", {"provider": "groq", "model": "fixture-model"}),
            ("fixture-secret-openai", {"provider": "openai", "model": "fixture-model"}),
            ("fixture-secret-groq", {"provider": "groq", "model": "different-model"}),
        ]
        removed = client.put(path, json={"provider": "groq", "model": "different-model", "remove_key": True}).json()
        assert not next(item for item in removed["providers"] if item["id"] == "groq")["has_key"]
        assert next(item for item in removed["providers"] if item["id"] == "openai")["has_key"]


@pytest.mark.skipif(os.name != "nt", reason="Windows file ACLs are unavailable.")
def test_default_windows_setup_can_save_a_key(app, monkeypatch, tmp_path):
    monkeypatch.delenv("MERCURIVOPS_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("MERCURIVOPS_DATABASE", raising=False)
    path = tmp_path / "protected-vault"
    monkeypatch.setattr(local_vault, "KEY_PATH", path)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "local-owner")
        workspace = create_workspace(client)
        fixture_key = "fixture-local-provider-key"
        result = client.put(workspace + "/model", json={
            "provider": "groq", "model": "fixture-model", "key": fixture_key,
        })
        assert result.status_code == 200, result.text
        assert path.is_file() and fixture_key.encode() not in path.read_bytes()
        assert local_vault.windows_local_key() == local_vault.windows_local_key()


@pytest.mark.skipif(os.name != "nt", reason="Windows file ACLs are unavailable.")
def test_windows_vault_falls_back_when_repo_vault_is_unreadable(monkeypatch, tmp_path):
    monkeypatch.setattr(local_vault, "KEY_PATH", tmp_path / "locked-vault")
    fallback = tmp_path / "user-home" / "local-vault.key"
    monkeypatch.setattr(local_vault, "FALLBACK_KEY_PATH", fallback)
    original = local_vault._read_or_create_windows_key

    def deny_repo_vault(target):
        if target == local_vault.KEY_PATH:
            raise PermissionError("Access is denied")
        return original(target)

    monkeypatch.setattr(local_vault, "_read_or_create_windows_key", deny_repo_vault)
    key = local_vault.windows_local_key()
    assert fallback.is_file() and local_vault.windows_local_key() == key
@pytest.mark.parametrize("provider", list(models.PROVIDERS))
def test_provider_stream_uses_catalog_endpoint(provider, monkeypatch):
    adapter = models.PROVIDERS[provider]

    @contextmanager
    def respond(method, url, **kwargs):
        assert method == "POST" and url == adapter.endpoint
        assert kwargs["json"][adapter.token_field] == 4096
        request = httpx.Request(method, url)
        yield httpx.Response(200, request=request, text=(
            'data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\n'
        ))

    monkeypatch.setattr(httpx, "stream", respond)
    assert list(models.stream_model("Review", [], [], "fixture-key", provider=provider, model="fixture")) == ["OK"]


def test_anthropic_native_stream_adapter(monkeypatch):
    @contextmanager
    def respond(method, url, **kwargs):
        assert method == "POST" and url == "https://api.anthropic.com/v1/messages"
        assert kwargs["headers"]["x-api-key"] == "anthropic-fixture-key"
        assert kwargs["headers"]["anthropic-version"] == "2023-06-01"
        assert kwargs["json"]["stream"] is True
        request = httpx.Request(method, url)
        yield httpx.Response(200, request=request, text=(
            'data: {"type":"content_block_delta","delta":{"text":"Claude "}}\n\n'
            'data: {"type":"content_block_delta","delta":{"text":"verified."}}\n\n'
            'data: {"type":"message_stop"}\n\n'
        ))

    monkeypatch.setattr(httpx, "stream", respond)
    chunks = list(models.stream_model(
        "Review", [], [], "anthropic-fixture-key", provider="anthropic", model="claude-sonnet-4-5",
    ))
    assert chunks == ["Claude ", "verified."]


def test_omniroute_gateway_without_key_and_v1_prefix(app, monkeypatch):
    @contextmanager
    def respond(method, url, **kwargs):
        assert url == "http://localhost:20128/v1/chat/completions"
        assert kwargs["json"]["model"] == "auto"
        request = httpx.Request(method, url)
        yield httpx.Response(200, request=request, text=(
            'data: {"choices":[{"delta":{"content":"OmniRoute ready."},"finish_reason":"stop"}]}\n\n'
        ))

    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.setattr(httpx, "stream", respond)
    assert list(models.stream_model("Check gateway", [], [], "", provider="omniroute", model="auto")) == [
        "OmniRoute ready.",
    ]
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "omni")
        workspace = create_workspace(client)
        updated = client.put(f"/api/v1{workspace}/model", json={"provider": "omniroute", "model": "auto"})
        assert updated.status_code == 200, updated.text
        assert updated.json()["provider"] == "omniroute"
        readiness = client.post(f"/api/v1{workspace}/model/readiness", json={"question": "Check gateway"}).json()
        # The gateway declares tool support, so it is offered to the agent; this is configuration, not live proof.
        assert readiness["ready_to_attempt"] and readiness["tool_calling"] and readiness["agent_ready"]
        assert not readiness["externally_verified"]
        adapter = models.PROVIDERS["omniroute"]
        monkeypatch.setitem(models.PROVIDERS, "omniroute", replace(
            adapter, capabilities=tuple(item for item in adapter.capabilities if item != "tools")))
        streamed = client.post(f"/api/v1{workspace}/chat", json={"question": "Check gateway"})
        assert streamed.status_code == 409, streamed.text
        detail = streamed.json()["detail"]
        assert detail["state"] == "UNSUPPORTED_CONFIGURATION"
        assert detail["tool_calling"] is False and detail["agent_ready"] is False


def test_task_based_api_routing_and_fallback(app, monkeypatch):
    calls = []

    def builder(*, provider="local", model=None, api_key=None, **_settings):
        calls.append((provider, model, api_key))
        if provider == "groq":
            return ScriptedReplyChatModel(fail=True, fail_kind="provider_error", fail_message="Groq rate-limited the request.")
        return ScriptedReplyChatModel(answer="Fallback answer.")

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", builder)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "router")
        workspace = create_workspace(client)
        assert client.put(f"/api/v1{workspace}/model", json={
            "provider": "groq", "model": "llama-3.3-70b-versatile", "key": "fixture-groq-key-123",
        }).status_code == 200
        assert client.put(f"/api/v1{workspace}/model", json={
            "provider": "openai", "model": "gpt-4.1-mini", "key": "fixture-openai-key-123",
        }).status_code == 200
        route_res = client.put(f"/api/v1{workspace}/routes", json={
            "routes": [{
                "task_type": "planning",
                "provider": "groq",
                "model": "llama-3.3-70b-versatile",
                "fallback_provider": "openai",
                "fallback_model": "gpt-4.1-mini",
            }],
        })
        assert route_res.status_code == 200, route_res.text
        chat_res = client.post(f"/api/v1{workspace}/chat", json={
            "question": "Plan deployment", "mode": "plan", "task_type": "planning",
        })
        assert chat_res.status_code == 200
        assert '"fallback_used": true' in chat_res.text
        assert '"task_type": "planning"' in chat_res.text
        assert '"mode": "plan"' in chat_res.text
        assert "Fallback answer." in chat_res.text
        assert calls == [
            ("groq", "llama-3.3-70b-versatile", "fixture-groq-key-123"),
            ("openai", "gpt-4.1-mini", "fixture-openai-key-123"),
        ]
        overview = client.get(f"/api/v1{workspace}/overview")
        assert overview.status_code == 200
        assert overview.json()["routes"][1]["provider"] == "groq"


def test_readiness_audit_plan_flow(app, monkeypatch):
    available = {"github_id": 21, "installation_id": 7, "name": "team/app"}
    monkeypatch.setattr(github, "oauth_exchange", lambda _code: "mock-token")
    monkeypatch.setattr(github, "api", lambda *_args: {"id": 22, "login": "dev"})
    monkeypatch.setattr(github, "available_repositories", lambda _token: iter([available]))
    monkeypatch.setattr(github, "paged", lambda *_args: iter([{"id": 21, "full_name": "team/app"}]))
    monkeypatch.setattr(github, "snapshot", lambda *_args: (
        "team/app", "ab" * 20, [("package.json", "b1", '{"name":"app"}')], False,
    ))
    with TestClient(app, headers={"Origin": ORIGIN}, follow_redirects=False) as client:
        login = client.get("/auth/github")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        assert client.get(f"/auth/github/callback?code=ok&state={state}").status_code == 307
        workspace = create_workspace(client)
        repo_id = client.post(workspace + "/repositories", json=available).json()["id"]
        assert client.post(f"{workspace}/repositories/{repo_id}/index", json={}).status_code == 200
        plan = client.post(f"/api/v1{workspace}/plans", json={
            "repository_id": repo_id, "objective": "Audit readiness", "plan_type": "readiness_audit",
        }).json()
        assert len(plan["steps"]) == 3
        p = f"/api/v1{workspace}/plans/{plan['plan_id']}"
        d = plan["digest"]
        assert client.post(p + "/approve", json={"digest": d}).json()["status"] == "approved"
        assert client.post(p + "/advance", json={"digest": d, "position": 0}).json()["next_step"] == 1
        assert client.post(p + "/advance", json={"digest": d, "position": 1}).json()["next_step"] == 2
        final = client.post(p + "/advance", json={"digest": d, "position": 2}).json()
        assert final["status"] == "completed"
        assert final["results"][2]["verdict"] == "PARTIAL"


def test_auto_intent_routing_and_length_finish_reason(app, monkeypatch):
    @contextmanager
    def respond(method, url, **kwargs):
        request = httpx.Request(method, url)
        yield httpx.Response(200, request=request, text=(
            'data: {"choices":[{"delta":{"content":"Partial CI audit."},"finish_reason":"length"}]}\n\n'
        ))

    monkeypatch.setattr(httpx, "stream", respond)
    assert list(models.stream_model("Audit", [], [], "fixture-key", provider="groq", model="fixture")) == [
        "Partial CI audit.",
    ]

    seen = []

    def builder(*, provider="local", model=None, api_key=None, **_settings):
        seen.append(provider)
        return ScriptedReplyChatModel(answer="Auto-routed to review.")

    def forbidden_stream(*_args, **_kwargs):
        raise AssertionError("Legacy direct models.stream_model path must not be used by workspace chat.")

    monkeypatch.setattr(models, "stream_model", forbidden_stream)
    monkeypatch.setattr(agent_runtime, "build_chat_model", builder)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "autointent")
        workspace = create_workspace(client)
        assert client.put(f"/api/v1{workspace}/model", json={
            "provider": "groq", "model": "llama-3.3-70b-versatile", "key": "fixture-groq-key-123",
        }).status_code == 200
        assert client.put(f"/api/v1{workspace}/routes", json={
            "routes": [{"task_type": "review", "provider": "groq", "model": "llama-3.3-70b-versatile"}],
        }).status_code == 200
        res = client.post(f"/api/v1{workspace}/chat", json={
            "question": "Audit CI/CD workflows", "mode": "auto", "task_type": "auto",
        })
        assert res.status_code == 200
        assert '"task_type": "review"' in res.text
        assert "Auto-routed to review." in res.text
        assert seen == ["groq"]
