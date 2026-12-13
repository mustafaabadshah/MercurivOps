from urllib.parse import parse_qs, urlsplit

import httpx

from foundation.store import Project, SelfServiceConnectionRecord, Workspace
from foundation.v3.connection_broker import SelfServiceConnectionView
from tests.test_product_account_oauth import isolated as isolated


def connect(isolated, identity, *, additional=False):
    app, owner, _, browser, base = isolated
    def provider(request):
        if request.method == "POST":
            return httpx.Response(200, json={"access_token": "controlled-multiple-account-" + str(identity),
                "token_type": "bearer", "expires_in": 3600})
        assert request.url.path == "/user"
        return httpx.Response(200, json={"id": identity, "login": "fixture-" + str(identity)})
    app.state.account_oauth_transport = httpx.MockTransport(provider)
    response = owner.post(base + "/account-authorization/github/start", params={"additional": str(additional).lower()})
    assert response.status_code == 201
    attempt = response.json()
    query = parse_qs(urlsplit(attempt["url"]).query)
    callback = urlsplit(query["redirect_uri"][0]).path
    assert browser.get(callback, params={"state": query["state"][0], "code": "controlled-multiple-code"}).status_code == 200
    return owner.post(base + "/account-authorization/attempts/" + attempt["id"] + "/complete")


def test_additional_accounts_reuse_immutable_identity_and_disconnect_independently(isolated):
    _, owner, other, _, base = isolated
    assert connect(isolated, 101).json() == {"status": "connected"}
    first, = owner.get(base + "/connections/v31").json()["connections"]
    assert connect(isolated, 102, additional=True).json() == {"status": "connected"}
    accounts = owner.get(base + "/connections/v31").json()["connections"]
    assert {item["external_account_id"] for item in accounts} == {"101", "102"}
    assert len({item["connection_id"] for item in accounts}) == 2
    assert connect(isolated, 102, additional=True).status_code == 200
    assert len(owner.get(base + "/connections/v31").json()["connections"]) == 2
    root = base + "/connections/v31/" + first["connection_id"]
    assert other.post(root + "/revoke").status_code == 404
    assert owner.post(root + "/revoke").status_code == 200
    current = {item["external_account_id"]: item["status"] for item in owner.get(base + "/connections/v31").json()["connections"]}
    assert current == {"101": "REVOKED", "102": "CONNECTED"}


def test_changing_default_identity_requires_explicit_additional_account_choice(isolated):
    _, owner, _, _, base = isolated
    assert connect(isolated, 101).status_code == 200
    assert connect(isolated, 102).status_code == 409
    accounts = owner.get(base + "/connections/v31").json()["connections"]
    assert len(accounts) == 1 and accounts[0]["external_account_id"] == "101"


def test_reauthorization_preserves_existing_project_and_organization_scope(isolated):
    app, owner, _, _, base = isolated
    assert connect(isolated, 101).status_code == 200
    account, = owner.get(base + "/connections/v31").json()["connections"]
    with app.state.database.begin() as db:
        row = db.get(SelfServiceConnectionRecord, account["connection_id"])
        organization = db.get(Workspace, row.workspace_id).organization_id
        db.add(Project(id="p3-scope-project", workspace_id=row.workspace_id, name="Scope fixture", created_at=1, updated_at=1))
        row.project_id, row.ownership_scope = "p3-scope-project", "PROJECT"
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.project_id, view.ownership_scope, view.organization_id = row.project_id, row.ownership_scope, organization
        row.connection_json = view.model_dump_json()
    assert connect(isolated, 101, additional=True).status_code == 200
    with app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, account["connection_id"])
        current = SelfServiceConnectionView.model_validate_json(row.connection_json)
        assert (row.project_id, current.project_id) == ("p3-scope-project", "p3-scope-project")
        assert row.ownership_scope == current.ownership_scope == "PROJECT"
        assert current.organization_id == organization
