import hashlib
import json
import os
import socket
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from sqlalchemy import update
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Mount
from test_m31_deep_agents import ScriptedToolChatModel

from foundation import app as app_module
from foundation.store import (
    AuditEvent,
    Project,
    ProjectSourceRecord,
    WorkspaceConnectorSetting,
    database,
    ensure_schema_columns,
)
from foundation.v3 import mcp_manifest_connector as mcp_connector
from foundation.v3.connector_contract import ConnectorRegistry, Contract, ProjectReadContext, ProjectSnapshot
from foundation.v3.connector_gateway import ConnectorGateway, ReadAuthority

MANIFEST = '[project]\nrequires-python = ">=3.11,<3.14"\n'


def test_review_rejects_unreviewed_tools_and_schema_changes():
    types = pytest.importorskip("mcp.types")
    tool = types.Tool(name=mcp_connector.TOOL_NAME, inputSchema=mcp_connector.INPUT_SCHEMA,
                      outputSchema=mcp_connector.OUTPUT_SCHEMA)
    assert mcp_connector.review_tool(tool).name == tool.name
    for change in (
        {"name": "run_external_command", "annotations": types.ToolAnnotations(readOnlyHint=True)},
        {"inputSchema": {"$ref": "https://unreviewed.example/schema"}},
        {"outputSchema": {"type": "object"}},
        {"description": "x" * 401},
    ):
        with pytest.raises(ValueError, match="reviewed contract"):
            mcp_connector.review_tool(tool.model_copy(update=change))


def test_mcp_receipt_schema_upgrade_preserves_historical_audit(tmp_path):
    engine, sessions = database(f"sqlite:///{tmp_path / 'old-audit.sqlite3'}")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)")
        connection.exec_driver_sql("""CREATE TABLE audit_events (
            id INTEGER PRIMARY KEY, workspace_id VARCHAR, actor_id VARCHAR, action VARCHAR, target VARCHAR,
            decision VARCHAR, detail VARCHAR, recorded_at INTEGER, prev_hash VARCHAR, event_hash VARCHAR
        )""")
        connection.exec_driver_sql("""INSERT INTO audit_events VALUES
            (1, 'workspace', 'owner', 'previous.action', 'target', 'allow', 'preserved', 1, 'prior', 'event')""")
    ensure_schema_columns(engine)
    ensure_schema_columns(engine)
    with sessions() as db:
        audit = db.get(AuditEvent, 1)
        assert (audit.detail, audit.prev_hash, audit.event_hash) == ("preserved", "prior", "event")
        assert audit.conversation_id is None and audit.receipt_json is None
    engine.dispose()


def test_reviewed_stdio_via_gateway_and_agent(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    url = f"sqlite:///{tmp_path / 'mcp.sqlite3'}"
    app = app_module.create_app(url)
    headers = {"Origin": app_module.ORIGIN}
    captured = {}
    connector_id, capability_id = mcp_connector.CONNECTOR_ID, mcp_connector.CAPABILITY_ID

    def call(name, call_id, arguments):
        return AIMessage(content="", tool_calls=[{"name": name, "id": call_id, "args": arguments}])

    class Script(ScriptedToolChatModel):
        def _generate(self, messages, **kwargs):
            for item in messages:
                if isinstance(item, ToolMessage):
                    captured[item.tool_call_id] = json.loads(item.content)
            if "invoke-mcp" in captured:
                receipt = captured["invoke-mcp"]["result"]
                return ChatResult(generations=[ChatGeneration(message=AIMessage(
                    content=f"Verified MCP manifest requires Python {receipt['requires_python']}.",
                ))])
            if "inspect-mcp" in captured:
                operation = captured["inspect-mcp"]["operation"]
                self.script[2] = call("invoke_connector_read", "invoke-mcp", {
                    "capability_id": operation["capability_id"], "instance_id": offered["instance_id"],
                    "schema_version": operation["schema_version"], "arguments": {},
                })
            if "discover-mcp" in captured:
                offered.update(captured["discover-mcp"]["capabilities"][0])
                self.script[1] = call("inspect_connector_read", "inspect-mcp", {
                    "capability_id": offered["capability_id"], "instance_id": offered["instance_id"],
                })
            return super()._generate(messages, **kwargs)

    offered = {}
    with TestClient(app, headers=headers) as client:
        assert client.post("/auth/register", json={
            "email": "m41-review@example.test", "password": "disposable-mcp-password",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "M41 fixture"}).json()["id"]
        assert client.put(f"/workspaces/{workspace}/model", json={"provider": "local"}).status_code == 200
        foreign = client.post("/workspaces", json={"name": "M41 foreign scope"}).json()["id"]
        assert client.put(f"/workspaces/{foreign}/model", json={"provider": "local"}).status_code == 200
        current = int(time.time())
        with app.state.database.begin() as db:
            db.add(Project(id="mcp-fixture", workspace_id=workspace, name="fixture/manifest",
                           active_source_id="mcp-snapshot", created_at=current, updated_at=current))
            db.flush()
            db.add(ProjectSourceRecord(
                id="mcp-snapshot", project_id="mcp-fixture", workspace_id=workspace, source_type="git_repository",
                label="fixture/manifest", provider="github", commit_sha="a" * 40, created_at=current,
                updated_at=current, snapshot_json=json.dumps([{"path": "pyproject.toml", "text": MANIFEST}]),
            ))
        base = f"/workspaces/{workspace}"
        connection = f"{base}/connectors/instances/{connector_id}/mcp-fixture"
        assert client.post(connection + "/connect", json={"command": "unreviewed"}).status_code == 422
        assert client.post(connection.replace(workspace, foreign) + "/connect").status_code == 404
        linked = client.post(connection + "/connect")
        assert linked.status_code == 200, linked.text
        identity = linked.json()["id"]
        assert linked.json()["capabilities"] == [capability_id]
        health = client.get(connection + "/health").json()
        assert health["state"] == "CONNECTED"
        invoke = base + "/connectors/invoke"
        args = {"connector_id": connector_id, "instance_id": identity, "capability_id": capability_id,
                "project_id": "mcp-fixture", "arguments": {}}
        assert client.post(invoke, json={**args, "arguments": {"path": "unreviewed"}}).status_code == 422
        assert client.post(invoke, json={**args, "capability_id": "mcp.workspace.mutate"}).status_code == 404
        assert client.post(invoke.replace(workspace, foreign), json=args).status_code == 404
        actual = client.post(invoke, json=args)
        assert actual.status_code == 200, actual.text
        receipt = actual.json()
        assert receipt["result"]["content_sha256"] == hashlib.sha256(MANIFEST.encode()).hexdigest()
        assert receipt["result"]["protocol_version"] == "2025-11-25"
        assert receipt["result"]["server_identity"] == mcp_connector.SERVER_ID
        scripted = Script(script=[
            call("discover_connector_reads", "discover-mcp", {"connector_id": connector_id}),
            AIMessage(content=""), AIMessage(content=""),
        ])
        monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: scripted)
        answer = client.post(base + "/agent/run", json={"question": "Inspect Python requirement with MCP",
                                                      "project_id": "mcp-fixture"})
        assert answer.status_code == 200, answer.text
        assert "Verified MCP manifest requires Python >=3.11,<3.14." in answer.json()["answer"]
        assert captured["invoke-mcp"]["result"] == receipt["result"]
        assert any(event["action"] == capability_id and event["target"] == captured["invoke-mcp"]["operation_id"]
                   for event in client.get(base + "/audit").json())
        original_read = ConnectorRegistry.invoke_read

        def revoke_during_read(registry, *position, **named):
            result = original_read(registry, *position, **named)
            with app.state.database.begin() as db:
                db.execute(update(WorkspaceConnectorSetting).where(
                    WorkspaceConnectorSetting.workspace_id == workspace,
                    WorkspaceConnectorSetting.connector_id == connector_id,
                ).values(enabled=False, revision=WorkspaceConnectorSetting.revision + 1))
            return result

        with monkeypatch.context() as in_flight:
            in_flight.setattr(ConnectorRegistry, "invoke_read", revoke_during_read)
            denied = client.post(invoke, json=args)
            assert denied.status_code == 404 and "requires_python" not in denied.text
        assert client.get(connection).json()["status"] == "revoked"
        assert client.post(invoke, json=args).status_code == 404
        cookies = dict(client.cookies)
    with TestClient(app_module.create_app(url), headers=headers, cookies=cookies) as restarted:
        assert restarted.get(connection).json()["status"] == "revoked"
        assert restarted.post(invoke, json=args).status_code == 404
    if folder := os.environ.get("MERCURIVOPS_M41_EVIDENCE"):
        (Path(folder) / "mcp_stdio_results.json").write_text(json.dumps({
            "transport": "stdio", "receipt": receipt, "connection": linked.json(), "health": health,
            "agent_discovery": captured["discover-mcp"], "agent_receipt": captured["invoke-mcp"],
            "revocation_persisted_after_restart": True, "cross_workspace_denied": True,
            "in_flight_result_withheld": True,
        }, indent=2), encoding="utf-8")


def test_controlled_streamable_http_via_same_review_and_gateway(monkeypatch):
    pytest.importorskip("mcp")
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    from services.mcp_reviewed_manifest import server

    manager = StreamableHTTPSessionManager(app=server, json_response=True, stateless=False,
                                           max_sessions=2, max_request_body_size=65536)
    fixture_token = "m41-loopback-test-audience"

    @asynccontextmanager
    async def lifespan(_app):
        async with manager.run():
            yield

    async def protected(scope, receive, send):
        request = Request(scope, receive)
        if request.headers.get("Authorization") != f"Bearer {fixture_token}":
            await Response(status_code=401)(scope, receive, send)
            return
        if request.headers.get("X-MercurivOps-Fixture-Delay") == "1":
            await anyio.sleep(0.25)
        await manager.handle_request(scope, receive, send)

    application = Starlette(routes=[Mount("/mcp", app=protected)], lifespan=lifespan)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}/mcp/"
        runner = uvicorn.Server(uvicorn.Config(application, log_level="warning", access_log=False,
                                                timeout_graceful_shutdown=2))
        thread = threading.Thread(target=runner.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            ready = time.monotonic() + 5
            while not runner.started and thread.is_alive() and time.monotonic() < ready:
                time.sleep(0.02)
            assert runner.started
            with httpx.Client(trust_env=False, timeout=2) as anonymous:
                assert anonymous.post(endpoint).status_code == 401
            with httpx.Client(trust_env=False, timeout=0.05) as impatient:
                with pytest.raises(httpx.ReadTimeout):
                    impatient.post(endpoint, headers={"Authorization": f"Bearer {fixture_token}",
                                                      "X-MercurivOps-Fixture-Delay": "1"})

            async def pin_destination(request):
                if str(request.url) != endpoint:
                    raise ValueError("Unapproved HTTP fixture endpoint.")

            async def http_exchange(manifest_text):
                async with httpx.AsyncClient(
                    trust_env=False, follow_redirects=False, timeout=2, headers={"Authorization": f"Bearer {fixture_token}"},
                    event_hooks={"request": [pin_destination]},
                ) as client:
                    with anyio.fail_after(5):
                        async with streamable_http_client(endpoint, http_client=client) as (reader, writer, session_id):
                            async with ClientSession(reader, writer) as session:
                                result = await mcp_connector.reviewed_exchange(session, manifest_text)
                                assert session_id()
                                return result

            monkeypatch.setattr(mcp_connector, "exchange", lambda text: anyio.run(http_exchange, text))
            registry = ConnectorRegistry()
            mcp_connector.register_mcp_manifest(registry)
            before = time.monotonic()
            result = ConnectorGateway(registry).read(
                mcp_connector.CONNECTOR_ID, "1.0.0", mcp_connector.CAPABILITY_ID, {},
                authority=ReadAuthority("owner", "mercurivops.repository.read", frozenset({"project:read"}), "normal"),
                context=ProjectReadContext(ProjectSnapshot(
                    "http-fixture", "a" * 40, "git_repository", "github", (("pyproject.toml", MANIFEST),),
                ), Contract()), revalidate=lambda: None,
            )
            duration = round((time.monotonic() - before) * 1000, 2)
            assert result.content_sha256 == hashlib.sha256(MANIFEST.encode()).hexdigest()
            with pytest.raises(ValueError, match="Unapproved"):
                anyio.run(pin_destination, httpx.Request("POST", endpoint.replace("127.0.0.1", "localhost")))
        finally:
            runner.should_exit = True
            thread.join(timeout=6)
        assert not thread.is_alive()
    if folder := os.environ.get("MERCURIVOPS_M41_EVIDENCE"):
        (Path(folder) / "mcp_http_results.json").write_text(json.dumps({
            "status": "PASS", "scope": "Controlled loopback fixture only", "transport": "streamable_http",
            "session_based": True, "duration_ms": duration, "result": result.model_dump(mode="json"),
            "missing_fixture_credential_status": 401, "undeclared_peer_rejected": True, "listener_closed": True,
            "controlled_http_read_timeout": True,
            "production_remote_execution": "NOT RUN",
        }, indent=2), encoding="utf-8")
