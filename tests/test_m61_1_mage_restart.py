"""M61.1 durable credential lifecycle through the ACTUAL production API + app restart.

Provisions through the real HTTP route, closes the app, builds a new application
instance on the same SQLite DB and authorized vault dir, and resolves through the
real production broker/adapter.
"""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.connection_broker import UniversalCredentialBroker

MENTOR = "https://mage.example.test"
EMAIL = "restart@example.test"
PASSWORD = "fixture-restart-password"


def _responder(seen):
    def responder(request):
        seen["api_key"] = request.url.params["api_key"]
        return httpx.Response(200, json={"pipelines": [{"uuid": "p1", "name": "orders"}]})

    return responder


def test_production_credential_resolves_after_app_restart(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    db_url = f"sqlite:///{tmp_path / 'restart.sqlite3'}"
    seen: dict[str, str] = {}

    app1 = app_module.create_app(db_url)
    app1.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    with TestClient(app1, headers={"Origin": app_module.ORIGIN}) as c1:
        assert c1.post("/auth/register", json={"email": EMAIL, "password": PASSWORD}).status_code == 201
        workspace = c1.post("/workspaces", json={"name": "Restart"}).json()["id"]
        with app1.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        created = c1.post(base, json={"api_server": MENTOR, "display_name": "Restart", "api_key": "restart-secret"})
        assert created.status_code == 201, created.text
        assert created.json()["credential_ref"], "credential was not provisioned"
        connection = created.json()["connection_id"]
        assert c1.post(base + "/" + connection + "/verify").status_code == 200
        assert seen["api_key"] == "restart-secret"

    # Application restart: new instance, same authorized DB + vault dir.
    seen.clear()
    app2 = app_module.create_app(db_url)
    app2.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c2.post("/auth/login", json={"email": EMAIL, "password": PASSWORD}).status_code == 200
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        verified = c2.post(base + "/" + connection + "/verify")
        assert verified.status_code == 200, verified.text
        # Resolved by the NEW process from durable storage, not API-process memory.
        assert seen["api_key"] == "restart-secret"


def test_revoked_credential_denied_after_app_restart(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    db_url = f"sqlite:///{tmp_path / 'revoked.sqlite3'}"
    seen: dict[str, str] = {}
    email = "revoked@example.test"

    app1 = app_module.create_app(db_url)
    app1.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    with TestClient(app1, headers={"Origin": app_module.ORIGIN}) as c1:
        assert c1.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
        workspace = c1.post("/workspaces", json={"name": "Revoked"}).json()["id"]
        with app1.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        created = c1.post(base, json={"api_server": MENTOR, "display_name": "Revoked", "api_key": "rev-secret"})
        connection = created.json()["connection_id"]
        cred_ref = created.json()["credential_ref"]
        owner_id = created.json()["owner_id"]

    # Revoke through the shared broker API on the same authorized storage.
    UniversalCredentialBroker(str(vault)).revoke_secret(cred_ref, workspace_id=workspace, owner_id=owner_id)

    seen.clear()
    app2 = app_module.create_app(db_url)
    app2.state.mage_adapter.transport = httpx.MockTransport(_responder(seen))
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c2.post("/auth/login", json={"email": email, "password": PASSWORD}).status_code == 200
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        denied = c2.post(base + "/" + connection + "/verify")
        assert denied.status_code == 502, denied.text
        assert "api_key" not in seen
