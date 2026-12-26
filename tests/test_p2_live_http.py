"""Actual loopback SSE observations, with an independent read-tool barrier."""
import json
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn

from foundation.app import ORIGIN
from tests.test_p2_discovery import RequestOracleModel, call
from tests.test_phase1 import app as app
from tests.test_phase1 import signup


@pytest.mark.parametrize("cancel", [False, True])
def test_sse_tool_start_reaches_real_client_before_handler_finishes(app, monkeypatch, cancel):
    from foundation.agent_runtime import runtime as module

    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    original = module.build_governed_tools
    def build(ctx):
        tools = original(ctx)
        def read(query, limit=5, **_kwargs):
            entered.set()
            assert release.wait(15)
            completed.set()
            return '{"status":"ok","evidence":"controlled file"}'
        tools["retrieve_repository_evidence"].func = read
        return tools
    monkeypatch.setattr(module, "build_governed_tools", build)
    model = RequestOracleModel(script=[call("retrieve_repository_evidence", {"query": "workflow"})])
    monkeypatch.setattr(module, "build_chat_model", lambda **kwargs: model)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    evidence = []
    observed_start = None
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Origin": ORIGIN}, timeout=20) as client:
            for _ in range(100):
                try:
                    if client.get("/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(.05)
            signup(client, "live" + str(cancel))
            workspace = client.post("/api/v1/workspaces/personal").json()["id"]
            base = "/api/v1/workspaces/" + workspace
            assert client.put(base + "/model", json={"provider": "local"}).status_code == 200
            conversation = None
            with client.stream("POST", base + "/chat", json={"question": "Inspect workflow", "new_conversation": True,
                               "use_agent_runtime": True, "mode": "ask"}) as response:
                assert response.status_code == 200
                label = ""
                for line in response.iter_lines():
                    if line.startswith("event: "):
                        label = line[7:]
                    if not line.startswith("data: "):
                        continue
                    data = json.loads(line[6:])
                    if label == "conversation_saved":
                        conversation = data["conversation_id"]
                    if label == "runtime":
                        evidence.append(data["type"])
                        if data["type"] == "tool_started":
                            observed_start = time.monotonic()
                            assert not completed.is_set()
                            if cancel:
                                assert conversation
                                path = base + "/conversations/" + conversation + "/runs/" + data["run_id"] + "/cancel"
                                assert client.post(path).json()["status"] == "CANCELLATION_REQUESTED"
                                assert not completed.is_set()
                            release.set()
            assert observed_start is not None and completed.is_set()
            assert evidence[-1] == ("run_cancelled" if cancel else "run_completed")
            assert len(model.observations) == (1 if cancel else 2)
        path = Path("artifacts/p2") / ("b-http-cancel.json" if cancel else "b-http-stream.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"transport": "ACTUAL_LOOPBACK_HTTP_SSE", "events": evidence,
                                   "tool_start_observed_before_completion": True, "cancel": cancel}) + "\n")
    finally:
        release.set()
        server.should_exit = True
        thread.join(5)
        listener.close()
