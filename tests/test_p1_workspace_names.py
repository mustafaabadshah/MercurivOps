from fastapi.testclient import TestClient

from foundation.app import ORIGIN
from foundation.store import Member, OrganizationMember, Project
from tests.test_phase1 import app as app
from tests.test_phase1 import signup


def test_personal_workspace_can_be_named_later_without_changing_authority(app):
    with TestClient(app, headers={"Origin": ORIGIN}) as owner, TestClient(app, headers={"Origin": ORIGIN}) as other:
        signup(owner, "p1-rename-owner")
        original = owner.post("/api/v1/workspaces/personal").json()
        base = "/api/v1/workspaces/" + original["id"]
        preflight = owner.options(base, headers={"Origin": ORIGIN, "Access-Control-Request-Method": "PATCH"})
        assert preflight.status_code == 200 and "PATCH" in preflight.headers["access-control-allow-methods"]
        assert owner.patch(base, headers={"Origin": "https://foreign.example.test"}, json={"name": "CSRF attempt"}).status_code == 403
        assert owner.patch(base, json={"name": "Team metadata", "organization_id": "other"}).status_code == 422
        assert owner.patch(base, json={"name": " "}).status_code == 422
        assert owner.patch(base, json={"name": "My engineering workspace"}).status_code == 200
        saved = owner.get("/api/v1/workspaces").json()[0]
        assert saved["name"] == "My engineering workspace"
        assert saved["id"] == original["id"] and saved["organization_id"] == original["organization_id"]
        assert saved["role"] == "owner"
        assert owner.get(base + "/model/readiness").json()["state"] == "NO_MODEL_CONFIGURED"
        signup(other, "p1-rename-other")
        assert other.patch(base, json={"name": "Unauthorized"}).status_code == 404
        user = other.get("/api/v1/me").json()["id"]
        with app.state.database.begin() as db:
            db.add(OrganizationMember(organization_id=saved["organization_id"], user_id=user, role="viewer"))
            db.add(Member(workspace_id=saved["id"], user_id=user, role="viewer"))
        assert other.patch(base, json={"name": "Viewer cannot rename"}).status_code == 404


def test_unconfigured_chat_does_not_onboard_a_url_before_model_denial(app, monkeypatch):
    from sqlalchemy import select

    from foundation import app as application

    def unexpected(*args, **kwargs):
        raise AssertionError("Model-unavailable request must not fetch or onboard a repository")
    monkeypatch.setattr(application, "onboard_repository_from_url", unexpected)
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        signup(client, "p1-model-before-source")
        workspace = client.post("/api/v1/workspaces/personal").json()["id"]
        base = "/api/v1/workspaces/" + workspace
        reply = client.post(base + "/chat", json={"question": "Investigate https://github.com/example/private", "new_conversation": True})
        assert reply.status_code == 409
        with app.state.database() as db:
            assert not list(db.scalars(select(Project)))
        client.put(base + "/model", json={"provider": "seed", "model": "fixture", "key": "fixture-local-credential"})
        readiness = client.post(base + "/model/readiness", json={"question": "plan a deployment", "mode": "plan"}).json()
        assert readiness["state"] == "UNSUPPORTED_CONFIGURATION" and not readiness["ready_to_attempt"]
