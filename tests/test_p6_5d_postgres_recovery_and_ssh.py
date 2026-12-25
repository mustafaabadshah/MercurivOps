"""P6.5D PostgreSQL P0-D recovery qualification & SSH contract closure tests."""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from foundation import app as application
from foundation.app import create_app
from foundation.store import AgentRun, AuditEvent, ChatMessage
from foundation.v3.composio_adapter import build_stateful_composio_harness
from services.migrate_database import upgrade
from tests.test_p3l_postgres_managed_resume import use_fixture_managed_provider
from tests.test_product_account_oauth import isolated as isolated
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg

ORIGIN = {"Origin": "https://localhost:3000"}


def _auth(client: TestClient, email: str, password: str = "Passw0rd!123") -> None:
    reg = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    if reg.status_code not in (200, 201):
        reg = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert reg.status_code == 200, reg.text


@pytest.mark.postgres
def test_p0_d_postgres_stale_worker_fenced_and_concurrent_reconcile(pg, tmp_path, monkeypatch):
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

    app1 = create_app(database_url=pg_url)
    use_fixture_managed_provider(app1, transport)
    with TestClient(app1, base_url="https://testserver", headers=ORIGIN) as client:
        _auth(client, "p65d-pg@example.com")
        ws_id = client.post("/api/v1/workspaces", json={"name": "P65D PG"}).json()["id"]
        assert client.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        chat_resp = client.post(
            f"/api/v1/workspaces/{ws_id}/chat",
            json={"question": "Investigate why my latest GitHub CI run failed", "new_conversation": True, "mode": "auto"},
        )
        assert chat_resp.status_code == 200
        conv_id = client.get(f"/api/v1/workspaces/{ws_id}/conversations").json()[0]["id"]
        interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
        interrupt_data = json.loads(interrupt_line[6:])
        thread_id = interrupt_data["thread_id"]
        attempt_id = interrupt_data["payload"]["attempt_id"]

        comp = client.post(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/complete")
        assert comp.status_code == 200
        conn_id = comp.json()["connection_id"]
        grant = client.post(
            f"/api/v1/workspaces/{ws_id}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "fixture/repository"},
        )
        assert grant.status_code == 201
        res_id = grant.json()["resource_id"]

        with factory() as db:
            run_id = db.scalar(select(AgentRun.id).where(AgentRun.thread_id == thread_id))
            assert run_id
            baseline_msgs = len(db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conv_id, ChatMessage.role == "assistant")).all())

        # Worker 1 enters resume_turn and pauses; lease expires and Worker 2 fences it -> RECONCILIATION_REQUIRED
        entered = threading.Event()
        release = threading.Event()
        orig_resume = runtime_mod.MercurivOpsAgentRuntime.resume_turn

        def _paused_resume(self, *args, **kwargs):
            entered.set()
            assert release.wait(timeout=15)
            return orig_resume(self, *args, **kwargs)

        monkeypatch.setattr(runtime_mod.MercurivOpsAgentRuntime, "resume_turn", _paused_resume)

        def _worker1() -> int:
            return client.post(
                f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
                json={"thread_id": thread_id, "connection_id": conn_id, "resource_id": res_id},
            ).status_code

        with ThreadPoolExecutor(max_workers=1) as pool:
            f1 = pool.submit(_worker1)
            assert entered.wait(timeout=10)
            # Simulate lease expiry in PostgreSQL while Worker 1 is stalled
            with factory() as db:
                row = db.get(AgentRun, run_id)
                meta = json.loads(row.result_json)
                meta["lease_expires_at"] = int(time.time()) - 10
                db.execute(
                    update(AgentRun)
                    .where(AgentRun.id == run_id)
                    .values(result_json=json.dumps(meta, sort_keys=True))
                )
                db.commit()

            # Worker 2 detects expired RESUMING lease -> transitions to RECONCILIATION_REQUIRED (409)
            w2 = client.post(
                f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
                json={"thread_id": thread_id, "connection_id": conn_id, "resource_id": res_id},
            )
            assert w2.status_code == 409
            assert "RECONCILIATION_REQUIRED" in w2.text

            # Release stalled Worker 1 -> must be fenced (409) and NOT overwrite RECONCILIATION_REQUIRED
            release.set()
            assert f1.result(timeout=15) == 409

        with factory() as db:
            run_after = db.get(AgentRun, run_id)
            assert run_after is not None and run_after.status == "RECONCILIATION_REQUIRED"
            msgs = db.scalars(select(ChatMessage).where(ChatMessage.conversation_id == conv_id, ChatMessage.role == "assistant")).all()
            assert len(msgs) == baseline_msgs
            assert all("CI Investigation" not in m.text for m in msgs)

        # Two concurrent PostgreSQL /reconcile attempts -> exactly one 200 and one 409
        barrier = threading.Barrier(2)

        def _reconcile() -> int:
            barrier.wait(timeout=10)
            return client.post(
                f"/api/v1/workspaces/{ws_id}/runs/{run_id}/reconcile",
                json={"action": "reopen_interrupt", "reason": "pg_concurrent_reconcile"},
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1 = pool.submit(_reconcile)
            r2 = pool.submit(_reconcile)
            assert sorted([r1.result(timeout=10), r2.result(timeout=10)]) == [200, 409]


@pytest.mark.postgres
def test_p0_d_postgres_restart_stranded_resuming_and_ambiguous_guard(pg, tmp_path, monkeypatch):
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
    transport, state = build_stateful_composio_harness()

    app1 = create_app(database_url=pg_url)
    use_fixture_managed_provider(app1, transport)
    with TestClient(app1, base_url="https://testserver", headers=ORIGIN) as c1:
        _auth(c1, "p65d-restart@example.com")
        saved_cookies = dict(c1.cookies)
        ws_id = c1.post("/api/v1/workspaces", json={"name": "P65D Restart"}).json()["id"]
        assert c1.put(f"/api/v1/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200
        chat_resp = c1.post(
            f"/api/v1/workspaces/{ws_id}/chat",
            json={"question": "Investigate why my latest GitHub CI run failed", "new_conversation": True, "mode": "auto"},
        )
        conv_id = c1.get(f"/api/v1/workspaces/{ws_id}/conversations").json()[0]["id"]
        interrupt_line = next(ln for ln in chat_resp.text.splitlines() if ln.startswith("data: ") and "AUTH_REQUIRED" in ln)
        interrupt_data = json.loads(interrupt_line[6:])
        thread_id = interrupt_data["thread_id"]
        attempt_id = interrupt_data["payload"]["attempt_id"]
        conn_id = c1.post(f"/api/v1/workspaces/{ws_id}/managed-integrations/attempts/{attempt_id}/complete").json()["connection_id"]
        res_id = c1.post(
            f"/api/v1/workspaces/{ws_id}/managed-integrations/{conn_id}/repositories/grant",
            json={"repository_full_name": "fixture/repository"},
        ).json()["resource_id"]

    with factory() as db:
        run_id = db.scalar(select(AgentRun.id).where(AgentRun.thread_id == thread_id))
        ambig_json = json.dumps({
            "phase": "RESUMING",
            "resume_token": "crashed_pg_tok",
            "started_at": int(time.time()) - 120,
            "lease_expires_at": int(time.time()) - 60,
            "external_action_attempted": True,
        }, sort_keys=True)
        db.execute(update(AgentRun).where(AgentRun.id == run_id).values(status="RESUMING", result_json=ambig_json))
        db.commit()

    app1.state.database.kw["bind"].dispose()
    # Restart into fresh app2 against same PostgreSQL DB
    state["tool_calls"].clear()
    app2 = create_app(database_url=pg_url)
    use_fixture_managed_provider(app2, transport)
    with TestClient(app2, base_url="https://testserver", headers=ORIGIN, cookies=saved_cookies) as c2:
        r_resume = c2.post(
            f"/api/v1/workspaces/{ws_id}/conversations/{conv_id}/resume-managed",
            json={"thread_id": thread_id, "connection_id": conn_id, "resource_id": res_id},
        )
        assert r_resume.status_code == 409
        assert "RECONCILIATION_REQUIRED" in r_resume.text
        assert state["tool_calls"] == []

        # Ambiguous external_action_attempted=True cannot reopen_interrupt (409); only mark_failed (200)
        assert c2.post(f"/api/v1/workspaces/{ws_id}/runs/{run_id}/reconcile", json={"action": "reopen_interrupt"}).status_code == 409
        r_fail = c2.post(
            f"/api/v1/workspaces/{ws_id}/runs/{run_id}/reconcile",
            json={"action": "mark_failed", "reason": "ambiguous_external_action_verified"},
        )
        assert r_fail.status_code == 200
        assert r_fail.json()["status"] == "FAILED"

    with factory() as db:
        audits = db.scalars(select(AuditEvent.action).where(AuditEvent.target == run_id)).all()
        assert "managed.run.stranded_reconciliation_required" in audits
        assert "managed.run.reconciled" in audits


def test_ssh_dedicated_strategies_and_legacy_separation(isolated):
    _app, owner, _other, _browser, base = isolated
    ws_id = base.split("/workspaces/")[1]

    # 1. private_key_brokered: missing key rejected (400/422), valid key persisted without exposing secret
    bad_pk = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.15", "port": 22, "username": "deploy",
        "auth_method": "private_key_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:testKey1",
    })
    assert bad_pk.status_code in (400, 422)

    pem_sentinel = "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET_SENTINEL_KEY\n-----END OPENSSH PRIVATE KEY-----"
    ok_pk = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.34", "port": 22, "username": "deploy",
        "auth_method": "private_key_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
        "private_key_or_secret": pem_sentinel,
    })
    assert ok_pk.status_code == 200, ok_pk.text
    assert "SECRET_SENTINEL_KEY" not in ok_pk.text

    # 2. device_local_key: LOCAL_AGENT without enrolled device fails closed (409); DIRECT_BACKEND stores no server-side secret
    no_dev_dl = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.16", "port": 22, "username": "ops",
        "auth_method": "device_local_key", "route": "LOCAL_AGENT",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert no_dev_dl.status_code == 409

    ok_dl = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.36", "port": 22, "username": "ops",
        "auth_method": "device_local_key", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert ok_dl.status_code == 200, ok_dl.text
    assert ok_dl.json().get("auth_method") == "device_local_key"

    # 3. password_brokered: missing password rejected (400/422), valid password accepted without leak
    bad_pw = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.17", "port": 22, "username": "ops",
        "auth_method": "password_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert bad_pw.status_code in (400, 422)

    ok_pw = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.35", "port": 22, "username": "ops",
        "auth_method": "password_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
        "private_key_or_secret": "ssh-password-sentinel-999",
    })
    assert ok_pw.status_code == 200, ok_pw.text
    assert "ssh-password-sentinel-999" not in ok_pw.text

    # 4. Generic v3.1 ssh api_token is separate legacy record and does NOT appear in /ssh/connections
    legacy_ssh = owner.post(f"{base}/connections/v31", json={
        "provider_id": "ssh", "display_name": "Legacy SSH Token",
        "ownership_scope": "PERSONAL", "auth_strategy": "api_token",
        "secret": "legacy-ssh-token-1234", "resources": ["10.24.0.99:/srv/legacy"],
    })
    assert legacy_ssh.status_code == 200
    ssh_conns = owner.get(f"/api/v1/workspaces/{ws_id}/ssh/connections").json()["connections"]
    ssh_hosts = [c.get("host_identity", {}).get("host", c.get("host")) for c in ssh_conns]
    assert "10.24.0.99" not in ssh_hosts
    assert {"93.184.216.34", "93.184.216.36", "93.184.216.35"} <= set(ssh_hosts)
