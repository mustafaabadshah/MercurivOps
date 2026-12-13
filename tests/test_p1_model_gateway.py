"""Controlled provider wire contracts and fresh workspace authority, no live calls."""

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from sqlalchemy import select

from foundation import models
from foundation.agent_runtime import model_adapter
from foundation.app import ORIGIN
from foundation.model_gateway import ModelConfigurationError, resolve_model
from foundation.store import ChatMessage, Member, WorkspaceModel
from tests.test_phase1 import app as app
from tests.test_phase1 import signup

EXPECTED_URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "groq": "https://api.groq.com/openai/v1/chat/completions",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    "seed": "https://ark.ap-southeast.bytepluses.com/api/v3/chat/completions",
    "deepseek": "https://api.deepseek.com/chat/completions",
    "mistral": "https://api.mistral.ai/v1/chat/completions",
    "omniroute": "http://localhost:20128/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
}


def path(client):
    return "/api/v1/workspaces/" + client.post("/api/v1/workspaces", json={"name": "P1 fixture"}).json()["id"]


@pytest.mark.parametrize("provider", EXPECTED_URLS)
def test_direct_provider_wire_identity(provider, monkeypatch):
    original = httpx.Client
    captured = []

    def reply(request):
        captured.append(request)
        assert str(request.url) == EXPECTED_URLS[provider]
        body = json.loads(request.content)
        assert body["model"] == "fixture-model" and body["stream"] is True
        if provider == "anthropic":
            assert request.headers["x-api-key"] == "fixture-credential"
            assert "authorization" not in request.headers
            assert body["system"] and body["messages"][-1]["role"] == "user"
            data = 'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"grounded"}}\n\ndata: {"type":"message_stop"}\n\n'
        else:
            assert request.headers["authorization"] == "Bearer fixture-credential"
            assert body["messages"][0]["role"] == "system"
            data = 'data: {"choices":[{"delta":{"content":"grounded"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=data)

    def stream(method, url, **kwargs):
        return original(transport=httpx.MockTransport(reply)).stream(method, url, **kwargs)

    monkeypatch.setattr(httpx, "stream", stream)
    assert "".join(models.stream_model("Question", [], [], "fixture-credential", provider=provider, model="fixture-model")) == "grounded"
    resolution = resolve_model(provider, "fixture-model", api_key="fixture-credential", credential_reference="owned-fixture")
    assert resolution.requested_model == resolution.effective_model == "fixture-model"
    assert "owned-fixture" not in json.dumps(resolution.public())
    assert "fixture-credential" not in repr(resolution)
    assert len(captured) == 1


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_graph_sdk_uses_correct_native_protocol(provider, monkeypatch):
    captured = []

    def reply(request):
        captured.append(request)
        assert str(request.url) == EXPECTED_URLS[provider]
        body = json.loads(request.content)
        assert body["model"] == "fixture-model"
        if provider == "openai":
            assert request.headers["authorization"] == "Bearer fixture-credential"
            assert body["tools"][0]["function"]["name"] == "read_evidence"
            return httpx.Response(200, json={"id": "p1", "object": "chat.completion", "created": 0, "model": "fixture-model",
                                           "choices": [{"index": 0, "message": {"role": "assistant", "content": "grounded"}, "finish_reason": "stop"}]})
        # Installed Anthropic SDK 2.17 uses native bearer API-key auth.
        assert request.headers["authorization"] == "Bearer fixture-credential"
        assert body["tools"][0]["name"] == "read_evidence" and "input_schema" in body["tools"][0]
        return httpx.Response(200, json={"id": "p1", "type": "message", "role": "assistant", "model": "fixture-model",
                                       "content": [{"type": "text", "text": "grounded"}], "stop_reason": "end_turn",
                                       "usage": {"input_tokens": 2, "output_tokens": 1}})

    if provider == "openai":
        client = httpx.Client(transport=httpx.MockTransport(reply))
        original = model_adapter.ChatOpenAI
        monkeypatch.setattr(model_adapter, "ChatOpenAI", lambda **kwargs: original(http_client=client, **kwargs))
    else:
        import httpx2
        import langchain_anthropic
        def native_reply(request):
            response = reply(request)
            return httpx2.Response(response.status_code, json=json.loads(response.content))
        client = httpx2.Client(transport=httpx2.MockTransport(native_reply))
        original = langchain_anthropic.ChatAnthropic
        monkeypatch.setattr(langchain_anthropic, "ChatAnthropic", lambda **kwargs: original(http_client=client, **kwargs))
    llm = model_adapter.build_chat_model(provider=provider, model="fixture-model", api_key="fixture-credential")
    tool = {"type": "function", "function": {"name": "read_evidence", "description": "Read authorized evidence", "parameters": {"type": "object", "properties": {}}}}
    assert llm.bind_tools([tool]).invoke([HumanMessage(content="Question")]).content == "grounded"
    assert len(captured) == 1


@pytest.mark.parametrize("provider", ["unknown", "openai", "local"])
def test_resolution_denies_bad_configuration_and_no_env_key(provider, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-authorized-for-the-workspace")
    model = "invalid model" if provider == "local" else "fixture"
    with pytest.raises(ModelConfigurationError):
        model_adapter.build_chat_model(provider=provider, model=model)


def test_unqualified_agent_tools_are_not_invented():
    assert resolve_model("seed", "fixture", api_key="fixture").ready
    with pytest.raises(ModelConfigurationError, match="Tool calling"):
        model_adapter.build_chat_model(provider="seed", model="fixture", api_key="fixture")
    assert resolve_model("local").public()["state"] == "LOCAL_EVIDENCE"


def test_runtime_does_not_invent_independent_verification(tmp_path):
    from langchain_core.messages import AIMessage

    from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
    from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
    from tests.test_m31_deep_agents import ScriptedToolChatModel
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=tmp_path / "p1-runtime.sqlite3")
    result = runtime.run_turn(question="Hello", thread_id="p1", ctx=ToolRuntimeContext(workspace_id="p1"),
                              chat_model=ScriptedToolChatModel(script=[AIMessage(content="No tools used")]))
    assert result.answer == "No tools used" and not result.tool_calls
    assert not any("verifying" in event.lower() or "verified" in event.lower() for event in result.status_events)


def test_closing_direct_stream_closes_transport_without_reading_more(monkeypatch):
    closed = []
    class Source(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
            raise AssertionError("Canceled stream must not be consumed further")
        def close(self):
            closed.append(True)
    original = httpx.Client
    def reply(request):
        return httpx.Response(200, stream=Source())
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kwargs: original(transport=httpx.MockTransport(reply)).stream(method, url, **kwargs))
    stream = models.stream_model("Question", [], [], "fixture", provider="openai", model="fixture")
    assert next(stream) == "first"
    stream.close()
    assert closed == [True]


@pytest.mark.parametrize("fault", ["invalid_key", "unsupported_model", "timeout", "partial_stream"])
def test_direct_failures_never_substitute_local_evidence(fault, monkeypatch):
    original = httpx.Client

    def reply(request):
        if fault == "timeout":
            raise httpx.ReadTimeout("Controlled timeout", request=request)
        if fault in {"invalid_key", "unsupported_model"}:
            return httpx.Response(401 if fault == "invalid_key" else 400, json={"error": "controlled"})
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"partial"}}]}\n\n')

    monkeypatch.setattr(httpx, "stream", lambda method, url, **kwargs: original(transport=httpx.MockTransport(reply)).stream(method, url, **kwargs))
    parts = []
    with pytest.raises((models.ProviderError, httpx.ReadTimeout)):
        for chunk in models.stream_model("Question", [], [], "fixture-key", provider="openai", model="fixture"):
            parts.append(chunk)
    assert "Local evidence" not in "".join(parts)


def test_readiness_is_current_tenant_scoped_and_blocks_unconfigured_chat(app, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "operator-key-must-not-be-used")
    with TestClient(app, headers={"Origin": ORIGIN}) as owner, TestClient(app, headers={"Origin": ORIGIN}) as other:
        signup(owner, "p1-owner")
        base = path(owner)
        readiness = owner.get(base + "/model/readiness").json()
        assert readiness["state"] == "NO_MODEL_CONFIGURED" and not readiness["ready_to_attempt"]
        assert owner.post(base + "/chat", json={"question": "Hello", "new_conversation": True}).status_code == 409
        with app.state.database() as db:
            assert not list(db.scalars(select(ChatMessage)))
        signup(other, "p1-other")
        assert other.get(base + "/model/readiness").status_code == 404
        owner.put(base + "/model", json={"provider": "openai", "model": "fixture-model"})
        assert owner.get(base + "/model/readiness").json()["state"] == "MISSING_CREDENTIALS"
        owner.put(base + "/model", json={"provider": "groq", "model": "fixture-model", "key": "fixture-owned-credential"})
        readiness = owner.get(base + "/model/readiness").json()
        assert readiness["ready_to_attempt"] and not readiness["externally_verified"]
        assert readiness["requested_model"] == readiness["effective_model"] == "fixture-model"
        assert "credential_reference" not in readiness and "fixture-owned-credential" not in json.dumps(readiness)
        owner.put(base + "/model", json={"provider": "groq", "model": "fixture-model", "remove_key": True})
        assert owner.get(base + "/model/readiness").json()["state"] == "MISSING_CREDENTIALS"


def test_personal_workspace_is_idempotent_and_does_not_undo_revocation(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "p1-personal")
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: client.post("/api/v1/workspaces/personal"), range(2)))
        assert all(reply.status_code == 200 for reply in replies)
        assert replies[0].json()["id"] == replies[1].json()["id"]
        assert len(client.get("/workspaces").json()) == 1
        assert replies[0].json()["name"] == "Personal workspace"
        with app.state.database.begin() as db:
            member = db.scalar(select(Member))
            member.status = "REVOKED"
        assert client.post("/api/v1/workspaces/personal").status_code == 403


def test_general_project_context_and_explicit_routes(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "p1-context")
        base = path(client)
        assert client.put(base + "/model", json={"provider": "local"}).status_code == 200
        project = client.post(base + "/projects", json={"name": "Notes without a repository"})
        assert project.status_code == 201 and project.json()["active_source_id"] is None
        assert client.post(base + "/chat", json={"question": "Hello", "new_conversation": True}).status_code == 200
        client.put(base + "/routes", json={"routes": [{"task_type": "review", "provider": "openai", "model": "fixture"}]})
        result = client.post(base + "/model/readiness", json={"question": "Review CI", "task_type": "review"}).json()
        assert result["state"] == "MISSING_CREDENTIALS"
        with app.state.database() as db:
            assert db.scalar(select(WorkspaceModel)).provider == "local"
