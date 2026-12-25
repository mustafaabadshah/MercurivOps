"""PostgreSQL-backed P3-L managed authorization resume & concurrency qualification."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.app import create_app
from foundation.store import AccountOAuthAttempt, AgentRun, RunAllowance
from foundation.v3.composio_adapter import build_stateful_composio_harness
from services.migrate_database import upgrade
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg

pytestmark = pytest.mark.postgres
ORIGIN = {"Origin": application.ORIGIN}


def _auth(client: TestClient, email: str, password: str = "Passw0rd!123") -> None:
    reg = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    if reg.status_code not in (200, 201):
        reg = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert reg.status_code == 200, reg.text


def use_fixture_managed_provider(app, transport):
    """Run this app's managed provider against the fake transport on production PostgreSQL.

    Production mode refuses every managed call until a live repository binding exists, so
    only provider resolution is marked non-production here; storage stays production.
    """
    app.state.composio_transport = transport
    app.state.production_persistence = False


def test_postgres_managed_auth_restart_resume_allowance_and_revocation(pg, tmp_path, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "production")
    monkeypatch.setenv("MERCURIVOPS_AUTH_METHODS", "local")
    monkeypatch.setattr(application, "ORIGIN", "https://localhost:3000")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "https://localhost:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(runtime_mod, "build_chat_model", lambda **_kwargs: BrowserEngineeringModel(script=[]))

    engine, factory = pg
    upgrade(engine)
    initialize(engine)
    pg_url = engine.url.render_as_string(hide_password=False)

    transport, _state = build_stateful_composio_harness()
    pg_origin = {"Origin": "https://localhost:3000"}

    # Process / App instance 1: initiate chat turn -> real PostgreSQL LangGraph interrupt()
    app1 = create_app(database_url=pg_url)
    use_fixture_managed_provider(app1, transport)
    with TestClient(app1, base_url="https://testserver", headers=pg_origin) as c1:
        _auth(c1, "p3l-owner@example.com")
        saved_cookies = dict(c1.cookies)
        ws_resp = c1.post("/api/v1/workspaces", json={"name": "P3L PG"})
        assert ws_resp.status_code == 201, ws_resp.text
        ws_id = ws_resp.json()["id"]
        assert c1.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200

        chat_resp = c1.post(
            f"/api/v1/workspaces/{ws_id}/chat",
            json={"question": "Investigate why my latest GitHub CI run failed", "new_conversation": True, "mode": "auto"},
        )
        assert chat_resp.status_code == 200
        assert "event: interrupt" in chat_resp.text
        conv_id = c1.get(f"/api/v1/workspaces/{ws_id}/conversations").json()[0]["id"]
        interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
        interrupt_data = json.loads(interrupt_line[6:])
        thread_id = interrupt_data["thread_id"]
        attempt_id = interrupt_data["payload"]["attempt_id"]

    with factory() as db:
        run_before = db.scalar(select(AgentRun).where(AgentRun.thread_id == thread_id))
        assert run_before is not None and run_before.status == "INTERRUPTED"
        allowances_before = db.scalars(select(RunAllowance)).all()
        assert len(allowances_before) == 1
        allowance_root_id = allowances_before[0].root_run_id
        consumed_before = allowances_before[0].consumed_units

    # Process / App instance 2 (simulating app restart): status polling, Connect Link, grant, and resume
    app2 = create_app(database_url=pg_url)
    use_fixture_managed_provider(app2, transport)
    with TestClient(app2, base_url="https://testserver", headers=pg_origin, cookies=saved_cookies) as c2:
        st_pending = c2.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/status")
        assert st_pending.status_code == 200
        assert st_pending.json()["status"] == "pending"
        assert st_pending.json()["can_auto_resume"] is False

        comp = c2.post(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/complete")
        assert comp.status_code == 200
        conn_id = comp.json()["connection_id"]
        # Replay attempt must be rejected
        assert c2.post(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/complete").status_code == 409

        st_connected_no_grant = c2.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/status")
        assert st_connected_no_grant.status_code == 200
        assert st_connected_no_grant.json()["status"] == "connected"
        assert st_connected_no_grant.json()["grant_ready"] is False
        assert st_connected_no_grant.json()["can_auto_resume"] is False

        grant = c2.post(
            f"/api/v1/workspaces/{ws_id}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "fixture/repository"},
        )
        assert grant.status_code == 201

        st_ready = c2.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/status")
        assert st_ready.status_code == 200
        assert st_ready.json()["can_auto_resume"] is True

        cat = c2.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/catalog")
        assert cat.status_code == 200
        gh_cat = next(t for t in cat.json()["toolkits"] if t["toolkit"] == "github")
        assert gh_cat["ready"] is True
        assert len(gh_cat["connected_accounts"]) == 1

        resumed = c2.post(
            f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
            json={"thread_id": thread_id, "connection_id": conn_id, "resource_id": grant.json()["resource_id"]},
        )
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "COMPLETED"
        assert "run 842" in resumed.json()["answer"]

        # Duplicate resume after completion must fail with 409
        dup = c2.post(
            f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
            json={"thread_id": thread_id},
        )
        assert dup.status_code == 409

    with factory() as db:
        allowance_after = db.get(RunAllowance, allowance_root_id)
        assert allowance_after is not None
        assert allowance_after.consumed_units >= consumed_before
        assert len(db.scalars(select(RunAllowance)).all()) == 1


def test_postgres_concurrent_resume_claim_and_revocation_safety(pg, tmp_path, monkeypatch):
    from foundation.agent_runtime import runtime as runtime_mod
    from tests.browser_backend import BrowserEngineeringModel

    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault2"))
    monkeypatch.setattr(runtime_mod, "build_chat_model", lambda **_kwargs: BrowserEngineeringModel(script=[]))

    engine, factory = pg
    upgrade(engine)
    pg_url = engine.url.render_as_string(hide_password=False)
    transport, state = build_stateful_composio_harness()

    app = create_app(database_url=pg_url)
    use_fixture_managed_provider(app, transport)
    with TestClient(app, headers=ORIGIN) as client:
        _auth(client, "p3l-race@example.com")
        ws_resp = client.post("/api/v1/workspaces", json={"name": "P3L PG Race"})
        assert ws_resp.status_code == 201, ws_resp.text
        ws_id = ws_resp.json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200

        chat_resp = client.post(
            f"/api/v1/workspaces/{ws_id}/chat",
            json={"question": "Investigate why my latest GitHub CI run failed", "new_conversation": True, "mode": "auto"},
        )
        conv_id = client.get(f"/api/v1/workspaces/{ws_id}/conversations").json()[0]["id"]
        interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
        interrupt_data = json.loads(interrupt_line[6:])
        thread_id = interrupt_data["thread_id"]
        attempt_id = interrupt_data["payload"]["attempt_id"]

        comp = client.post(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/complete")
        conn_id = comp.json()["connection_id"]
        grant = client.post(
            f"/api/v1/workspaces/{ws_id}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "fixture/repository"},
        )
        assert grant.status_code == 201
        assert grant.json()["resource_id"] == "github-repository:managed:31"
        assert [c["slug"] for c in state["tool_calls"]] == ["GITHUB_GET_A_REPOSITORY"]
        state["tool_calls"].clear()
        res_id = grant.json()["resource_id"]

        # Concurrent resume attempts: exactly one 200 and one 409
        def _do_resume():
            return client.post(
                f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
                json={"thread_id": thread_id, "connection_id": conn_id, "resource_id": res_id},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_do_resume)
            f2 = pool.submit(_do_resume)
            statuses = sorted([f1.result(), f2.result()])
        assert statuses == [200, 409]
        assert len(state["tool_calls"]) == 4
        assert [c["slug"] for c in state["tool_calls"]] == [
            "GITHUB_GET_A_REPOSITORY",
            "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
            "GITHUB_GET_A_REPOSITORY",
            "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
        ]

        # Revoking connection blocks any future attempt status auto-resume & execution and revokes upstream
        rev_resp = client.post(f"/api/v1/workspaces/{ws_id}/connections/v31/{conn_id}/revoke")
        assert rev_resp.status_code == 200
        assert rev_resp.json()["upstream_revocation"] == "revoked"
        assert len(state["revoked_accounts"]) == 1
        st_revoked = client.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/status")
        assert st_revoked.status_code == 200
        assert st_revoked.json()["can_auto_resume"] is False

        # Expired attempt transitions to expired and never auto-resumes
        with factory() as db:
            att = db.get(AccountOAuthAttempt, attempt_id)
            att.status = "pending"
            att.expires = int(time.time()) - 5
            db.commit()
        st_expired = client.get(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/status")
        assert st_expired.status_code == 200
        assert st_expired.json()["status"] == "expired"
        assert st_expired.json()["can_auto_resume"] is False
