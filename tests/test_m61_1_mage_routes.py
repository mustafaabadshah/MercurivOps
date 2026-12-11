import httpx
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import Project
from foundation.v3.mage_engineering import MageAdapter

MENTOR = "https://mage.example.test"


def _adapter(pipelines):
    def responder(request):
        return httpx.Response(200, json={"pipelines": pipelines})
    return MageAdapter(lambda _cid, _identity: "fixture-api-key", transport=httpx.MockTransport(responder))


def test_mage_connection_create_and_verify(tmp_path):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'mage.sqlite3'}",
                                mage_adapter=_adapter([{"uuid": "p1", "name": "orders", "type": "python"}]))
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "mage@example.test", "password": "fixture-mage-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Mage"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        created = client.post(base, json={"api_server": MENTOR, "display_name": "Mage lab"})
        assert created.status_code == 201, created.text
        assert created.json()["status"] == "VERIFICATION_PENDING"
        connection = created.json()["connection_id"]
        verified = client.post(base + "/" + connection + "/verify")
        assert verified.status_code == 200, verified.text
        assert verified.json()["status"] == "CONNECTED"


def test_mage_connection_verify_rejects_application_error(tmp_path):
    def responder(request):
        return httpx.Response(200, json={"error": {"code": 401, "message": "invalid key", "type": "unauthorized"}, "status": 200})

    app = app_module.create_app(f"sqlite:///{tmp_path / 'mage2.sqlite3'}",
                                mage_adapter=MageAdapter(lambda _c, _i: "k", transport=httpx.MockTransport(responder)))
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "mage2@example.test", "password": "fixture-mage-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Mage2"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        base = f"/workspaces/{workspace}/projects/lab/mage/connections"
        connection = client.post(base, json={"api_server": MENTOR, "display_name": "Mage2"}).json()["connection_id"]
        assert client.post(base + "/" + connection + "/verify").status_code == 502
