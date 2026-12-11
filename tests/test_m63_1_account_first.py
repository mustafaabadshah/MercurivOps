"""M63.1 account-first ownership: personal privacy and explicit project scope."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as app_module
from foundation.store import Member, OrganizationMember, Project, User, Workspace

PASSWORD = "fixture-account-first-password"


def _client(app):
    client = TestClient(app, headers={"Origin": app_module.ORIGIN})
    client.__enter__()
    return client


def test_personal_connection_is_private_and_project_scope_is_visible(tmp_path):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'account-first.sqlite3'}")
    owner = _client(app)
    member = _client(app)
    try:
        assert owner.post("/auth/register", json={"email": "owner@example.test", "password": PASSWORD}).status_code == 201
        assert member.post("/auth/register", json={"email": "member@example.test", "password": PASSWORD}).status_code == 201
        workspace = owner.post("/workspaces", json={"name": "Account first"}).json()["id"]
        with app.state.database.begin() as db:
            member_id = db.scalar(select(User.id).where(User.identity == "email:member@example.test"))
            organization_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == workspace))
            db.add(Member(workspace_id=workspace, user_id=member_id, role="member"))
            db.add(OrganizationMember(organization_id=organization_id, user_id=member_id, role="member"))
            db.add(Project(id="proj_a", workspace_id=workspace, name="Project A", created_at=1, updated_at=1))
            db.add(Project(id="proj_b", workspace_id=workspace, name="Project B", created_at=1, updated_at=1))

        personal = owner.post(f"/workspaces/{workspace}/connections/v31", json={
            "provider_id": "github", "display_name": "Owner personal", "ownership_scope": "PERSONAL",
            "secret": "ghp_synthetic_owner_personal", "resources": ["owner/private-repo"],
        })
        assert personal.status_code == 200, personal.text
        personal_id = personal.json()["connection_id"]
        assert personal.json()["project_id"] is None

        shared = owner.post(f"/workspaces/{workspace}/connections/v31", json={
            "provider_id": "jenkins", "display_name": "Project A Jenkins", "ownership_scope": "PROJECT",
            "project_id": "proj_a", "secret": "synthetic-jenkins-token", "resources": ["job/ci"],
        })
        assert shared.status_code == 200, shared.text

        owner_list = owner.get(f"/workspaces/{workspace}/connections/v31").json()["connections"]
        member_response = member.get(f"/workspaces/{workspace}/connections/v31")
        assert member_response.status_code == 200, member_response.text
        member_list = member_response.json()["connections"]
        assert {item["connection_id"] for item in owner_list} >= {personal_id, shared.json()["connection_id"]}
        assert personal_id not in {item["connection_id"] for item in member_list}
        assert shared.json()["connection_id"] in {item["connection_id"] for item in member_list}

        assert member.post(f"/workspaces/{workspace}/connections/v31/{personal_id}/revoke").status_code in {403, 404}
        assert member.post(f"/workspaces/{workspace}/connections/v31/{personal_id}/rotate",
                           json={"new_secret": "synthetic-replacement"}).status_code in {403, 404}

        assert owner.post(f"/workspaces/{workspace}/connections/v31/{personal_id}/revoke").status_code == 200
        revoked = owner.get(f"/workspaces/{workspace}/connections/v31").json()["connections"]
        assert next(item for item in revoked if item["connection_id"] == personal_id)["status"] == "REVOKED"
    finally:
        member.__exit__(None, None, None)
        owner.__exit__(None, None, None)
