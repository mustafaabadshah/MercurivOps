"""The workspace's own OpenAI-compatible model server, against a fake server on this computer (not a live one)."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation import custom_server
from foundation.model_gateway import resolve_model

MODEL = "vendor/thinker-20b(high)"
PLAIN = "vendor/Plain Model 3"
KEY = "sk_fixture_key_0123456789"
# What Paranine documents as accepted; it refuses anything else with 400 unknown_parameter.
CHAT_FIELDS = {"model", "messages", "stream", "stream_options", "temperature", "tools", "tool_choice",
               "parallel_tool_calls", "max_tokens", "n"}


class Fake:
    """Records what reaches the server and answers in the OpenAI shape."""

    def __init__(self):
        self.seen, self.status, self.refuse_tools, self.running_total = [], 200, False, False

    def handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def reply(self, status, payload, content_type="application/json"):
                body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "https://elsewhere.example.test/v1/models")
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                fake.seen.append(("GET", self.path, self.headers.get("Authorization"), None))
                if fake.status != 200:
                    return self.reply(fake.status, {"error": {"message": "secret detail"}})
                return self.reply(200, {"object": "list", "data": [{"id": MODEL}, {"id": PLAIN}, {"id": "bad\nname"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.seen.append(("POST", self.path, self.headers.get("Authorization"), body))
                if fake.refuse_tools and body.get("tools"):
                    return self.reply(400, {"error": {"code": "upstream_rejected"}})
                if fake.status != 200:
                    return self.reply(fake.status, {"error": {"message": "secret detail"}})
                probe = any(t["function"]["name"] == "report_ready" for t in body.get("tools") or [])
                message = {"role": "assistant", "content": "" if probe else "Answer from your own server."}
                if probe:
                    message["tool_calls"] = [{"id": "c1", "type": "function",
                                              "function": {"name": "report_ready", "arguments": "{}"}}]
                head = {"id": "r1", "created": 1, "model": body["model"]}
                if not body.get("stream"):
                    return self.reply(200, {**head, "object": "chat.completion", "choices": [
                        {"index": 0, "message": message, "finish_reason": "stop"}]})
                parts = [{"delta": {"role": "assistant", "content": message["content"]}, "finish_reason": None},
                         {"delta": {}, "finish_reason": "stop"}]
                pieces = [{"choices": [{"index": 0, **part}]} for part in parts]
                if fake.running_total:  # as Paranine does for gpt-oss-120b: the total so far, with every piece
                    pieces = [{**piece, "usage": {"prompt_tokens": 100, "completion_tokens": count, "total_tokens": 100 + count}}
                              for count, piece in enumerate([*pieces, {"choices": []}], start=5)]
                stream = "".join("data: " + json.dumps({**head, "object": "chat.completion.chunk", **piece}) + "\n\n"
                                 for piece in pieces)
                return self.reply(200, (stream + "data: [DONE]\n\n").encode(), "text/event-stream")

        return Handler


@pytest.fixture
def servers():
    started = []

    def start():
        fake = Fake()
        server = ThreadingHTTPServer(("127.0.0.1", 0), fake.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        started.append(server)
        fake.address = f"http://127.0.0.1:{server.server_port}/v1"
        return fake

    yield start
    for server in started:
        server.shutdown()
        server.server_close()


@pytest.fixture
def people(tmp_path):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'server.sqlite3'}")
    headers = {"Origin": app_module.ORIGIN}
    with TestClient(app, headers=headers) as owner, TestClient(app, headers=headers) as outsider:
        for client, label in ((owner, "owner"), (outsider, "outsider")):
            assert client.post("/auth/register", json={
                "email": f"{label}@example.test", "password": "fixture-password-long"}).status_code == 201
        base = "/workspaces/" + owner.post("/workspaces", json={"name": "Server"}).json()["id"]
        yield owner, outsider, base


def settings(client, base):
    return client.get(base + "/model").json()


def test_lists_the_servers_models_and_saves_nothing_until_connected(people, servers):
    owner, outsider, base = people
    fake = servers()
    listed = owner.post(base + "/model/server/models", json={"address": fake.address, "key": KEY})
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()["models"]] == [PLAIN, MODEL]  # the broken name is left out
    assert KEY not in listed.text
    assert settings(owner, base)["custom_server"] is None
    assert outsider.post(base + "/model/server/models", json={"address": fake.address, "key": KEY}).status_code == 404
    assert outsider.put(base + "/model/server",
                        json={"address": fake.address, "key": KEY, "model": MODEL}).status_code == 404
    assert outsider.delete(base + "/model/server").status_code == 404
    assert len(fake.seen) == 1  # an outsider's requests never reached the server


def test_connects_after_a_real_tool_call_and_the_chat_runs_on_that_server(people, servers):
    owner, _outsider, base = people
    fake = servers()
    connected = owner.put(base + "/model/server", json={"address": fake.address, "key": KEY, "model": MODEL})
    assert connected.status_code == 200, connected.text
    assert KEY not in connected.text
    body = connected.json()
    assert body["provider"] == "custom" and body["model"] == MODEL
    assert body["custom_server"]["agent_steps"] is True and body["custom_server"]["address"] == fake.address
    ready = owner.get(base + "/model/readiness").json()
    assert ready["ready_to_attempt"] and ready["tool_calling"] and ready["effective_model"] == MODEL

    reply = owner.post(base + "/chat", json={"question": "What can you do?", "new_conversation": True})
    assert "Answer from your own server." in reply.text and "event: done" in reply.text, reply.text
    chats = [(path, auth, sent) for method, path, auth, sent in fake.seen[1:] if method == "POST"]
    assert chats, "the agent turn did not reach the server"
    for path, auth, sent in chats:
        assert path == "/v1/chat/completions" and auth == f"Bearer {KEY}" and sent["model"] == MODEL
        assert set(sent) <= CHAT_FIELDS, set(sent) - CHAT_FIELDS
        # Without asking, a streamed reply comes with no token count and the cost cannot be told.
        assert not sent.get("stream") or sent.get("stream_options") == {"include_usage": True}
    assert any(sent.get("stream") for _path, _auth, sent in chats)


def test_a_saved_key_never_goes_to_a_new_address(people, servers):
    owner, _outsider, base = people
    first, second = servers(), servers()
    assert owner.put(base + "/model/server",
                     json={"address": first.address, "key": KEY, "model": MODEL}).status_code == 200
    # The same address needs no key again; this is how the chat switches models.
    assert owner.post(base + "/model/server/models", json={}).json()["current"] == MODEL
    assert owner.put(base + "/model/server", json={"model": PLAIN}).status_code == 200
    assert first.seen[-1][2] == f"Bearer {KEY}"
    assert owner.put(base + "/model/server", json={"address": second.address, "model": MODEL}).status_code == 200
    assert [auth for _method, _path, auth, _body in second.seen] == [None]
    assert not next(p for p in settings(owner, base)["providers"] if p["id"] == "custom")["has_key"]


def test_a_model_that_refuses_tools_is_chat_only(people, servers):
    owner, _outsider, base = people
    fake = servers()
    fake.refuse_tools = True
    connected = owner.put(base + "/model/server", json={"address": fake.address, "key": KEY, "model": PLAIN})
    assert connected.json()["custom_server"]["agent_steps"] is False
    refused = owner.post(base + "/chat", json={"question": "Plan a change", "new_conversation": True})
    assert refused.status_code == 409 and "Tool calling is not qualified" in refused.text


@pytest.mark.parametrize("status, words", [
    (401, "rejected the API key"), (402, "no credit left"), (429, "limiting requests"),
    (302, "redirected to another address"), (500, "HTTP 500"),
])
def test_says_plainly_why_the_server_did_not_work(people, servers, status, words):
    owner, _outsider, base = people
    fake = servers()
    fake.status = status
    result = owner.post(base + "/model/server/models", json={"address": fake.address, "key": KEY})
    assert result.status_code == 422 and words in result.json()["detail"]
    assert "secret detail" not in result.text  # the server's own words are not repeated


def test_removing_the_server_forgets_its_key_and_routes(people, servers):
    owner, _outsider, base = people
    fake = servers()
    assert owner.put(base + "/model/server",
                     json={"address": fake.address, "key": KEY, "model": MODEL}).status_code == 200
    assert owner.put(base + "/routes", json={"routes": [
        {"task_type": "coding", "provider": "custom", "model": MODEL}]}).status_code == 200
    removed = owner.delete(base + "/model/server").json()
    assert removed["custom_server"] is None and removed["provider"] != "custom"
    assert not next(p for p in removed["providers"] if p["id"] == "custom")["has_key"]
    assert not any(route["provider"] for route in owner.get(base + "/routes").json()["routes"])


def test_brackets_and_spaces_are_only_for_your_own_server(people):
    owner, _outsider, base = people
    refused = owner.put(base + "/model", json={"provider": "groq", "model": MODEL, "key": KEY})
    assert refused.status_code == 422
    assert resolve_model("groq", MODEL, api_key=KEY).state == "UNSUPPORTED_CONFIGURATION"
    adapter = custom_server.adapter("https://models.example.test/v1", tools=True)
    assert resolve_model("custom", MODEL, api_key=KEY, adapter=adapter).ready


@pytest.mark.parametrize("typed, address", [
    ("sovereign.paranine.com/", "https://sovereign.paranine.com/v1"),
    ("https://models.example.test/openai/v1/chat/completions", "https://models.example.test/openai/v1"),
    ("localhost:11434", "http://localhost:11434/v1"),
])
def test_completes_the_typed_address(monkeypatch, typed, address):
    monkeypatch.setattr(custom_server, "_addresses", lambda *_: {"93.184.216.34"})
    assert custom_server.normalize_address(typed) == address


@pytest.mark.parametrize("typed, resolves_to", [
    ("", "93.184.216.34"),
    ("http://models.example.test", "93.184.216.34"),
    ("https://user:pass@models.example.test", "93.184.216.34"),
    ("https://models.example.test/v1?key=1", "93.184.216.34"),
    ("ftp://models.example.test", "93.184.216.34"),
    ("https://metadata.google.internal", "93.184.216.34"),
    ("https://sneaky.example.test", "169.254.169.254"),
])
def test_refuses_an_unsafe_address(monkeypatch, typed, resolves_to):
    monkeypatch.setattr(custom_server, "_addresses", lambda *_: {resolves_to})
    with pytest.raises(custom_server.ServerError):
        custom_server.normalize_address(typed)


def test_hides_paranines_non_chat_models_and_shows_price_and_region(monkeypatch):
    public = {"models": [
        {"model": "paranine/chat", "kind": "chat", "supports_tools": True, "pool": ["pk"],
         "input_price_pkr_per_million": "30.0780", "output_price_pkr_per_million": "150.3900"},
        {"model": "paranine/embed", "kind": "embedding", "pool": ["pk"]},
    ]}
    sent = []

    def answer(request):
        sent.append((request.url.path, request.headers.get("authorization")))
        if request.url.path == "/api/public/models":
            return httpx.Response(200, json=public)
        return httpx.Response(200, json={"data": [{"id": "paranine/chat"}, {"id": "paranine/embed"}]})

    monkeypatch.setattr(custom_server, "TRANSPORT", httpx.MockTransport(answer))
    row, = custom_server.list_models("https://sovereign.paranine.com/v1", KEY)
    assert row == {"id": "paranine/chat", "tools": True, "region": "Runs in Pakistan",
                   "price": "Rs 30 in, Rs 150 out per 1M tokens"}
    assert sent == [("/v1/models", f"Bearer {KEY}"), ("/api/public/models", None)]  # the public list gets no key


def test_a_running_token_total_is_counted_once(servers):
    from foundation.agent_runtime.model_adapter import OwnServerChat

    fake = servers()
    fake.running_total = True
    model = OwnServerChat(model=PLAIN, api_key=KEY, base_url=fake.address, use_responses_api=False, stream_usage=True, streaming=True)
    for said in (model.invoke("hi"), asyncio.run(model.ainvoke("hi"))):
        assert said.content == "Answer from your own server."
        assert {key: said.usage_metadata[key] for key in ("input_tokens", "output_tokens", "total_tokens")} == {
            "input_tokens": 100, "output_tokens": 7, "total_tokens": 107}
