"""M61.1 Mage resource grants, revocation, and authorization boundaries (route level)."""

from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project

MENTOR = "https://mage.example.test"
PASSWORD = "fixture-mage-grants-password"


def _pipelines(*uuids):
    def responder(request):
        return httpx.Response(200, json={"pipelines": [{"uuid": u, "name": u, "blocks": []} for u in uuids]})

    return responder


def _setup(tmp_path, monkeypatch, email="grants@example.test"):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    app = app_module.create_app(f"sqlite:///{tmp_path / 'grants.sqlite3'}")
    app.state.mage_adapter.transport = httpx.MockTransport(_pipelines("p1", "p2"))
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    assert client.post("/auth/register", json={"email": email, "password": PASSWORD}).status_code == 201
    workspace = client.post("/workspaces", json={"name": "Grants"}).json()["id"]
    with app.state.database.begin() as db:
        db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
    base = f"/workspaces/{workspace}/projects/lab/mage/connections"
    created = client.post(base, json={"api_server": MENTOR, "display_name": "Grants", "api_key": "grant-secret"})
    assert created.status_code == 201, created.text
    connection = created.json()["connection_id"]
    assert client.post(base + "/" + connection + "/verify").status_code == 200
    return app, client, base, connection


def test_grant_create_and_exact_pipeline_scope(tmp_path, monkeypatch):
    _app, client, base, connection = _setup(tmp_path, monkeypatch)
    try:
        grant = client.post(base + "/" + connection + "/grants",
                            json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]})
        assert grant.status_code == 201, grant.text
        assert grant.json()["resource_id"] == "p1"
        assert grant.json()["permitted_operations"] == ["mage.pipeline.inspect"]
        # Unknown pipeline on this connection is denied.
        foreign = client.post(base + "/" + connection + "/grants",
                              json={"resource_id": "p9", "permitted_operations": ["mage.pipeline.inspect"]})
        assert foreign.status_code == 409
        # Over-broad (mutating) operations are rejected.
        broad = client.post(base + "/" + connection + "/grants",
                            json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.run"]})
        assert broad.status_code == 422
    finally:
        client.__exit__(None, None, None)


def test_grant_revocation(tmp_path, monkeypatch):
    _app, client, base, connection = _setup(tmp_path, monkeypatch, email="revoke-grant@example.test")
    try:
        grant = client.post(base + "/" + connection + "/grants",
                            json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.runs.list"]}).json()
        revoked = client.post(base + "/" + connection + "/grants/" + grant["grant_id"] + "/revoke")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "REVOKED"
        again = client.post(base + "/" + connection + "/grants/" + grant["grant_id"] + "/revoke")
        assert again.json()["status"] == "REVOKED"
    finally:
        client.__exit__(None, None, None)


def test_connection_revocation_revokes_credential_and_grants(tmp_path, monkeypatch):
    _app, client, base, connection = _setup(tmp_path, monkeypatch, email="revoke-conn@example.test")
    try:
        client.post(base + "/" + connection + "/grants",
                    json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]})
        revoked = client.post(base + "/" + connection + "/revoke")
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["status"] == "REVOKED"
        # Credential retired: further verification fails closed.
        assert client.post(base + "/" + connection + "/verify").status_code == 404
    finally:
        client.__exit__(None, None, None)


def test_foreign_user_cannot_grant(tmp_path, monkeypatch):
    app, client, base, connection = _setup(tmp_path, monkeypatch, email="owner-grants@example.test")
    try:
        outsider = TestClient(app, headers={"Origin": app_module.ORIGIN})
        outsider.__enter__()
        assert outsider.post("/auth/register", json={"email": "outsider@example.test", "password": PASSWORD}).status_code == 201
        attempt = outsider.post(base + "/" + connection + "/grants",
                                json={"resource_id": "p1", "permitted_operations": ["mage.pipeline.inspect"]})
        assert attempt.status_code in (403, 404), attempt.text
        outsider.__exit__(None, None, None)
    finally:
        client.__exit__(None, None, None)


def test_owner_pipeline_review_route(tmp_path, monkeypatch):
    _app, client, base, connection = _setup(tmp_path, monkeypatch, email="owner-pipelines@example.test")
    try:
        reviewed = client.get(base + "/" + connection + "/pipelines")
        assert reviewed.status_code == 200, reviewed.text
        assert {p["uuid"] for p in reviewed.json()["pipelines"]} == {"p1", "p2"}
    finally:
        client.__exit__(None, None, None)
