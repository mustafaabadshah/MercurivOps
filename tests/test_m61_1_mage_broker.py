import httpx
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project

MENTOR = "https://mage.example.test"


def test_production_mage_broker_provisions_and_resolves_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    seen = {}

    def responder(request):
        seen["api_key"] = request.url.params["api_key"]
        return httpx.Response(200, json={"pipelines": [{"uuid": "p1", "name": "orders"}]})

    app = app_module.create_app(f"sqlite:///{tmp_path / 'mageprod.sqlite3'}")  # no injected adapter
    app.state.mage_adapter.transport = httpx.MockTransport(responder)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "mageprod@example.test", "password": "fixture-mage-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "MageProd"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        created = client.post(base, json={"api_server": MENTOR, "display_name": "MageProd", "api_key": "provisioned-secret-key"})
        assert created.status_code == 201, created.text
        assert created.json()["credential_ref"], "credential was not provisioned"
        connection = created.json()["connection_id"]
        verified = client.post(base + "/" + connection + "/verify")
        assert verified.status_code == 200, verified.text
        assert verified.json()["status"] == "CONNECTED"
        assert seen["api_key"] == "provisioned-secret-key"


def test_production_mage_verify_fails_closed_without_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault2"))

    def responder(request):
        return httpx.Response(200, json={"pipelines": []})

    app = app_module.create_app(f"sqlite:///{tmp_path / 'mageprod2.sqlite3'}")
    app.state.mage_adapter.transport = httpx.MockTransport(responder)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "mageprod2@example.test", "password": "fixture-mage-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "MageProd2"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        created = client.post(base, json={"api_server": MENTOR, "display_name": "MageProd2"})
        connection = created.json()["connection_id"]
        assert client.post(base + "/" + connection + "/verify").status_code == 502
