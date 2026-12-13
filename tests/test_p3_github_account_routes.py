import json

import httpx
from sqlalchemy import delete, select

from foundation.store import Member, OrganizationMember, ResourceGrantRecord, Session, Workspace
from tests.test_p3_account_lifecycle import authorize
from tests.test_p3_github_reads import provider
from tests.test_product_account_oauth import isolated as isolated


def connected(isolated, monkeypatch):
    app, owner, _, _, base = isolated
    monkeypatch.setenv("GITHUB_APP_ID", "7")
    attempt, *_ = authorize(isolated)
    assert owner.post(base + "/account-authorization/attempts/" + attempt["id"] + "/complete").json() == {"status": "connected"}
    account, = owner.get(base + "/connections/v31").json()["connections"]
    state, calls, client = provider("p3-controlled-access")
    app.state.github_account_transport = client.transport
    root = base + "/connections/v31/" + account["connection_id"] + "/github"
    return app, owner, root, state, calls, client


SELECTION = {"installation_id": 9, "repository_id": 31}
FILE = {**SELECTION, "path": "app.py", "commit": "a" * 40}


def test_account_discovery_selection_and_pinned_read_require_current_canonical_grant(isolated, monkeypatch):
    app, owner, root, state, calls, _ = connected(isolated, monkeypatch)
    assert owner.post(root + "/repositories/file", json=FILE).status_code == 403
    assert calls == []
    assert owner.get(root + "/installations").json() == {
        "installations": [{"installation_id": 9, "account": "fixture"}], "truncated": False}
    listing = owner.get(root + "/installations/9/repositories")
    assert listing.status_code == 200 and listing.json()["repositories"][0]["repository_id"] == 31
    assert owner.post(root + "/repositories/select", json={**SELECTION, "installation_id": 10}).status_code == 403
    with app.state.database() as db:
        assert db.scalar(select(ResourceGrantRecord)) is None
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    result = owner.post(root + "/repositories/file", json=FILE)
    assert result.status_code == 200 and result.json()["text"] == "hello\n"
    assert result.json()["blob_sha"] == "ce013625030ba8dba906f756967f9e9ca394464a"
    assert "p3-controlled-access" not in result.text
    state["repositories"] = []
    assert owner.post(root + "/repositories/file", json=FILE).status_code == 403
    assert sum("/contents/" in request.url.path for request in calls) == 1


def test_cross_tenant_revoked_grant_and_mutation_claim_never_reach_provider(isolated, monkeypatch):
    app, owner, root, _, calls, _ = connected(isolated, monkeypatch)
    _, _, other, _, _ = isolated
    assert other.get(root + "/installations").status_code in {403, 404}
    assert owner.post(root + "/repositories/select", json={**SELECTION, "operation": "write"}).status_code == 422
    assert calls == []
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    with app.state.database.begin() as db:
        row = db.scalar(select(ResourceGrantRecord))
        view = json.loads(row.grant_json)
        view["status"] = row.status = "REVOKED"
        row.grant_json = json.dumps(view)
        revoked_id = row.id
    before = len(calls)
    assert owner.post(root + "/repositories/file", json=FILE).status_code == 403
    assert len(calls) == before
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    with app.state.database() as db:
        assert db.get(ResourceGrantRecord, revoked_id).status == "REVOKED"
    renewed = owner.get(root + "/repositories/selected").json()["repositories"]
    assert len(renewed) == 1 and renewed[0]["grant_id"] != revoked_id


def test_revocation_during_provider_read_discards_content(isolated, monkeypatch):
    app, owner, root, _, calls, client = connected(isolated, monkeypatch)
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201

    def transport(request):
        response = client.transport.handle_request(request)
        if "/contents/" in request.url.path:
            with app.state.database.begin() as db:
                row = db.scalar(select(ResourceGrantRecord))
                view = json.loads(row.grant_json)
                view["status"] = row.status = "REVOKED"
                row.grant_json = json.dumps(view)
        return response

    app.state.github_account_transport = httpx.MockTransport(transport)
    result = owner.post(root + "/repositories/file", json=FILE)
    assert result.status_code == 403 and "hello" not in result.text
    assert sum("/contents/" in request.url.path for request in calls) == 1


def test_sharing_one_repository_never_shares_account_discovery_or_revives_revoked_delegation(isolated, monkeypatch):
    app, owner, root, _, _, _ = connected(isolated, monkeypatch)
    _, _, other, _, base = isolated
    workspace_id = base.rsplit("/", 1)[1]
    other_id = other.get("/api/v1/me").json()["id"]
    with app.state.database.begin() as db:
        workspace = db.get(Workspace, workspace_id)
        db.add(OrganizationMember(organization_id=workspace.organization_id, user_id=other_id, role="member"))
        db.add(Member(workspace_id=workspace_id, user_id=other_id, role="member"))
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    selected, = owner.get(root + "/repositories/selected").json()["repositories"]
    connection_root = root.removesuffix("/github")
    share = owner.post(connection_root + "/share", json={"grantee_user_id": other_id,
        "resource_id": "github-repository:9:31", "permitted_operations": ["github.account.repository.read"]})
    assert share.status_code == 200
    assert other.post(root + "/repositories/file", json=FILE).status_code == 200
    assert other.get(root + "/installations").status_code == 404
    assert other.post(root + "/repositories/select", json=SELECTION).status_code == 404
    assert other.post(root + "/repositories/file", json={**FILE, "repository_id": 32}).status_code == 403
    assert owner.post(connection_root + "/shares/" + selected["grant_id"] + "/revoke").status_code == 200
    assert other.post(root + "/repositories/file", json=FILE).status_code == 403
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert other.post(root + "/repositories/file", json=FILE).status_code == 403


def test_platform_session_revocation_during_read_discards_content(isolated, monkeypatch):
    app, owner, root, _, _, client = connected(isolated, monkeypatch)
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    user_id = owner.get("/api/v1/me").json()["id"]

    def transport(request):
        response = client.transport.handle_request(request)
        if "/contents/" in request.url.path:
            with app.state.database.begin() as db:
                db.execute(delete(Session).where(Session.user_id == user_id))
        return response

    app.state.github_account_transport = httpx.MockTransport(transport)
    response = owner.post(root + "/repositories/file", json=FILE)
    assert response.status_code == 401 and "hello" not in response.text
