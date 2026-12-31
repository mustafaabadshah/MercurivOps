"""The API for other UIs: what a key opens, what it never opens, and the shape of every answer."""
import json
import os
import re
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute

from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.runtime import AgentTurnResult
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, drafting_blocked
from foundation.routes import open_api

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "docs/api/open_api.json"
sys.path.insert(0, str(ROOT / "tests"))
from m41_uch_fixture import create_project, make_m41_env, new_client, register, seed_local_project  # noqa: E402

OPEN = {("GET", "/open/projects"), ("GET", "/open/projects/{project_id}"), ("GET", "/open/projects/{project_id}/changes"),
        ("POST", "/open/projects/{project_id}/changes"), ("POST", "/open/projects/{project_id}/chats"),
        ("GET", "/open/chats/{chat_id}"), ("POST", "/open/chats/{chat_id}")}
OLDER = {("GET", "/workspaces/{workspace_id}/overview"), ("GET", "/workspaces/{workspace_id}/chat"),
         ("POST", "/workspaces/{workspace_id}/chat"), ("GET", "/workspaces/{workspace_id}/evaluations/run")}


@pytest.fixture
def world(tmp_path, monkeypatch):
    env = make_m41_env(tmp_path, monkeypatch)
    env.turns = []

    def turn(_runtime, **given):
        env.turns.append(given)
        plans = [{"plan_id": "p1", "digest": "d" * 64}] if given["ctx"].plan_wanted else []
        return AgentTurnResult(answer=f"Answer {len(env.turns)}", thread_id=given["thread_id"], runtime_engine="deepagents", drafted_plans=plans)

    monkeypatch.setattr(MercurivOpsAgentRuntime, "run_turn", turn)
    with new_client(env) as owner:
        env.owner = owner
        env.wid = register(owner, email="owner@example.test", workspace_name="Mine")["workspace_id"]
        env.project = create_project(owner, env.wid, "Shop")
        seed_local_project(env.app, workspace_id=env.wid, project_id=env.project, commit_sha="a" * 40,
                           snapshot_docs=[{"path": "app.py", "text": "print('hi')\n"}])

        def key(*scopes, wid=env.wid, client=owner):
            made = client.post(f"/api/v1/workspaces/{wid}/tokens", json={"name": "other app", "scopes": list(scopes)})
            assert made.status_code == 201, made.text
            return new_client(env, headers={"Authorization": f"Bearer {made.json()['token']}"}), made.json()["id"]

        env.key = key
        yield env


def _routes(app):
    """Every address once. Newer FastAPI versions keep an included router whole, and MercurivOps includes its router twice."""
    found = {}
    for route in app.routes:
        for item in route.original_router.routes if hasattr(route, "original_router") else [route]:
            if isinstance(item, APIRoute):
                found[item.path.removeprefix("/api/v1"), *sorted(item.methods)] = item
    return list(found.values())


def _uses_auth(dependant):
    return any(getattr(item.call, "__name__", "") == "auth" or _uses_auth(item) for item in dependant.dependencies)


def test_a_key_with_every_right_opens_only_the_listed_addresses(world):
    ui, _ = world.key("projects", "chat", "change", "read", "evals")
    assert set(world.application.SDK_ROUTE_SCOPES) == OPEN | OLDER
    tried = 0
    for route in _routes(world.app):
        path = "/api/v1" + re.sub(r"\{(\w+)(?::\w+)?\}", lambda found: world.wid if found[1] == "workspace_id" else "1", route.path)
        for method in route.methods - {"HEAD", "OPTIONS"}:
            if (method, route.path) in OPEN | OLDER:
                continue
            tried += 1
            if _uses_auth(route.dependant):
                assert ui.request(method, path, json={}).status_code == 403, (method, route.path)
            elif method == "GET" and "{" not in route.path:  # open to everyone, so the key must not show more
                assert ui.get(path, follow_redirects=False).status_code == new_client(world).get(path, follow_redirects=False).status_code, route.path
    assert tried > 400


def test_another_ui_looks_asks_and_goes_on(world):
    ui, _ = world.key("projects", "chat")
    assert ui.get("/api/v1/open/projects").json() == [{"id": world.project, "name": "Shop"}]
    state = ui.get(f"/api/v1/open/projects/{world.project}").json()
    assert (state["name"], state["beside"], state["last_backup"]) == ("Shop", [], None) and state["app"]["state"] in ("stopped", "unknown")
    assert ui.get(f"/api/v1/open/projects/{world.project}/changes").json() == []

    first = ui.post(f"/api/v1/open/projects/{world.project}/chats", json={"text": "What does it print?"}).json()
    assert first == {"chat_id": first["chat_id"], "answer": "Answer 1", "link": f"http://127.0.0.1:3000/?conversation={first['chat_id']}"}
    second = ui.post(f"/api/v1/open/chats/{first['chat_id']}", json={"text": "And then?"}).json()
    assert (second["chat_id"], second["answer"]) == (first["chat_id"], "Answer 2")
    chat = ui.get(f"/api/v1/open/chats/{first['chat_id']}").json()
    assert [(item["role"], item["text"]) for item in chat["messages"]] == [
        ("user", "What does it print?"), ("assistant", "Answer 1"), ("user", "And then?"), ("assistant", "Answer 2")]
    # The same facts as on the page, also for the follow-up, but nothing that acts: no connector, no plan, no change.
    assert len(world.turns) == 2 and all("[What happened in this project" in turn["turn_preflight_note"] for turn in world.turns)
    ctx = world.turns[1]["ctx"]
    assert (ctx.allow_mutation, ctx.connector_reads, ctx.plan_wanted, drafting_blocked(ctx)) == (False, {}, False, True)
    assert not drafting_blocked(ToolRuntimeContext(workspace_id="w"))
    # Its owner finds the chat on the page.
    assert first["chat_id"] in world.owner.get(f"/api/v1/workspaces/{world.wid}/conversations").text


def test_a_wish_for_a_change_waits_for_the_owner(world):
    ui, _ = world.key("change")
    asked = ui.post(f"/api/v1/open/projects/{world.project}/changes", json={"text": "Print bye instead"}).json()
    assert asked["waiting"] is True and world.turns[0]["ctx"].plan_wanted and world.turns[0]["ctx"].propose_changes_fn is None
    conversation = f"/api/v1/workspaces/{world.wid}/conversations/{asked['chat_id']}"
    assert world.owner.get(conversation).json()["asked_by"] == "other app"  # the owner sees who asked, before approving
    for path, body in ((f"{conversation}/runs/r/plans/p1/approve", {"digest": "d" * 64}), (f"{conversation}/auto-approve", {"on": True}),
                       (f"/api/v1/workspaces/{world.wid}/projects/{world.project}/app-run/run", {"commit": "a" * 40})):
        assert ui.post(path, json=body).status_code == 403


def test_a_key_reaches_only_its_own_workspace_and_its_own_chats(world):
    ui, _ = world.key("projects", "chat", "change")
    page = world.owner.post(f"/api/v1/workspaces/{world.wid}/chat", json={
        "question": "Mine alone", "new_conversation": True, "project_id": world.project})
    own = re.search(r'"conversation_id": "([0-9a-f]{32})"', page.text)[1]
    second, _ = world.key("chat")
    of_second = second.post(f"/api/v1/open/projects/{world.project}/chats", json={"text": "Hello"}).json()["chat_id"]
    for chat in (own, of_second, "0" * 32):
        assert ui.get(f"/api/v1/open/chats/{chat}").status_code == ui.post(f"/api/v1/open/chats/{chat}", json={"text": "x"}).status_code == 404
    with new_client(world) as other:
        theirs = register(other, email="other@example.test", workspace_name="Theirs")["workspace_id"]
        project = create_project(other, theirs, "Secret")
        assert ui.get("/api/v1/open/projects").json() == [{"id": world.project, "name": "Shop"}]
        for path in (f"/projects/{project}", f"/projects/{project}/changes"):
            assert ui.get(f"/api/v1/open{path}").status_code == 404
        for path in (f"/projects/{project}/chats", f"/projects/{project}/changes"):
            assert ui.post(f"/api/v1/open{path}", json={"text": "x"}).status_code == 404


def test_a_key_stops_at_its_rights_its_limit_its_removal_and_the_emergency_stop(world, monkeypatch):
    look, _ = world.key("projects")
    ask = f"/api/v1/open/projects/{world.project}/chats"
    assert look.post(ask, json={"text": "x"}).status_code == 403
    assert world.owner.get("/api/v1/open/projects").status_code == 401  # a signed-in browser is no key

    ui, key_id = world.key("projects", "chat")
    monkeypatch.setattr(open_api, "QUESTIONS_A_DAY", 2)
    assert ui.post(ask, json={"text": "One"}).status_code == 200
    assert ui.post(f"/api/v1/workspaces/{world.wid}/chat", json={"question": "Two", "mode": "ask"}).status_code == 200  # the older address counts too
    refused = ui.post(ask, json={"text": "Three"})
    assert refused.status_code == 429 and "2 questions" in refused.json()["detail"] and len(world.turns) == 2
    assert ui.post(f"/api/v1/workspaces/{world.wid}/chat", json={"question": "Four", "mode": "ask"}).status_code == 429
    assert ui.get("/api/v1/open/projects").status_code == 200  # looking is not counted

    control = f"/api/v1/workspaces/{world.wid}/control"
    halted = {**world.owner.get(control).json(), "kill_switch_state": "emergency_halt"}
    assert world.owner.put(control, json=halted).status_code == 200
    assert ui.get("/api/v1/open/projects").status_code == 423
    assert world.owner.put(control, json={**halted, "kill_switch_state": "normal"}).status_code == 200
    assert world.owner.post(f"/api/v1/workspaces/{world.wid}/tokens/{key_id}/revoke", json={}).status_code == 200
    assert ui.get("/api/v1/open/projects").status_code == 401


def test_the_shape_of_every_answer_is_written_down(world):
    """Other UIs are built on docs/api/open_api.json. After a wanted change: MERCURIVOPS_WRITE_OPEN_API=1 pytest tests/test_open_api.py"""
    found = get_openapi(title="MercurivOps for other UIs", version="1", servers=[{"url": "http://127.0.0.1:8100/api/v1"}],
                        routes=[route for route in _routes(world.app) if route.path.startswith("/open/")])
    for path in found["paths"].values():
        for call in path.values():
            call["responses"].pop("422", None)  # FastAPI's own words
    found["components"]["schemas"] = {name: shape for name, shape in found["components"]["schemas"].items() if "Validation" not in name}
    if os.getenv("MERCURIVOPS_WRITE_OPEN_API") == "1":
        CONTRACT.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    assert found == json.loads(CONTRACT.read_text(encoding="utf-8"))
    assert {(method.upper(), path) for path, calls in found["paths"].items() for method in calls} == OPEN


def test_the_command_line_is_such_a_ui(world, monkeypatch, capsys):
    from cli.mercurivops import main

    ui, _ = world.key("projects", "chat", "change")
    monkeypatch.setattr(httpx, "request", lambda method, url, *, headers, timeout, json: ui.request(method, url.removeprefix("http://127.0.0.1:8100"), json=json))
    said = []
    for words in (["projects"], ["project", world.project], ["ask", world.project, "What is it?"], ["change", world.project, "Print bye"]):
        assert main(["open", *words]) == 0
        said.append(json.loads(capsys.readouterr().out))
    assert said[0][0]["name"] == said[1]["name"] == "Shop" and said[2]["answer"] == "Answer 1" and said[3]["waiting"] is True
    assert main(["open", "continue", said[2]["chat_id"], "And?"]) == 0
    assert main(["open", "ask", "not-a-project", "What?"]) == 1 and "404" in capsys.readouterr().err
