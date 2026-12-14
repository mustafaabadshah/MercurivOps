"""P3 final continuation acceptance: contextual chat, project association, sharing, and restore quarantine."""
import os

import pytest

from foundation.store import Member, OrganizationMember, SelfServiceConnectionRecord, Workspace
from foundation.v3.connection_broker import UniversalCredentialBroker
from tests.test_p3_github_account_routes import FILE, SELECTION, connected
from tests.test_product_account_oauth import isolated as isolated


def test_contextual_chat_without_project_and_optional_project_association(isolated, monkeypatch):
    _app, owner, root, _state, _calls, _client = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200

    res_list = owner.get(base + "/account-resources")
    assert res_list.status_code == 200
    items = res_list.json()["resources"]
    assert len(items) == 1
    ctx_key = items[0]["context_key"]
    connection_id = items[0]["connection_id"]
    assert items[0]["repository_name"] == "fixture/repository"

    # 1. General Chat with connected repository context (no project required)
    resp = owner.post(base + "/chat", json={
        "question": "Summarize this connected repository",
        "account_resource_id": ctx_key,
        "new_conversation": True,
        "mode": "ask",
    })
    assert resp.status_code == 200
    convs = owner.get(base + "/conversations").json()
    assert convs and convs[0]["account_resource_id"] == ctx_key
    assert convs[0]["project_id"] is None
    conv_id = convs[0]["id"]

    # 2. Clear and replace conversation context
    assert owner.put(f"{base}/conversations/{conv_id}/context", json={"account_resource_id": None}).status_code == 200
    assert owner.get(f"{base}/conversations/{conv_id}").json()["account_resource_id"] is None
    assert owner.put(f"{base}/conversations/{conv_id}/context", json={"account_resource_id": ctx_key}).status_code == 200

    # 3. Optional project creation and association
    proj = owner.post(base + "/projects", json={"name": "CI Triage"}).json()
    assoc = owner.post(f"{base}/projects/{proj['id']}/sources/account-repository", json={
        "connection_id": connection_id,
        "resource_id": items[0]["resource_id"],
        "label": items[0]["repository_name"],
    })
    assert assoc.status_code == 201
    src_id = assoc.json()["source_id"]
    proj_detail = owner.get(f"{base}/projects/{proj['id']}").json()
    assert proj_detail["active_source_id"] == src_id
    assert proj_detail["sources"][0]["selectable"] is True

    # 4. Detach from project without revoking underlying account or grant
    assert owner.delete(f"{base}/projects/{proj['id']}/sources/{src_id}").status_code == 200
    assert owner.get(f"{base}/projects/{proj['id']}").json()["active_source_id"] is None
    assert len(owner.get(base + "/account-resources").json()["resources"]) == 1

    # 5. Re-associate, then revoke grant -> project source & chat context fail closed
    assoc2 = owner.post(f"{base}/projects/{proj['id']}/sources/account-repository", json={
        "connection_id": connection_id,
        "resource_id": items[0]["resource_id"],
    })
    assert assoc2.status_code == 201
    grant_id = items[0]["grant_id"]
    assert owner.post(f"{base}/connections/v31/{connection_id}/shares/{grant_id}/revoke").status_code == 200
    assert owner.get(f"{base}/projects/{proj['id']}").json()["sources"][0]["selectable"] is False
    assert owner.post(base + "/chat", json={
        "question": "Read after revoke",
        "project_id": proj["id"],
        "new_conversation": True,
    }).status_code == 403
    assert owner.post(base + "/chat", json={
        "question": "Read after revoke",
        "account_resource_id": ctx_key,
        "new_conversation": True,
    }).status_code == 403


def test_personal_project_and_organization_sharing_semantics(isolated, monkeypatch):
    app, owner, root, _state, _calls, _client = connected(isolated, monkeypatch)
    _, _, other, _, base = isolated
    workspace_id = base.split("/")[-1]
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
    items = owner.get(base + "/account-resources").json()["resources"]
    connection_id = items[0]["connection_id"]
    resource_id = items[0]["resource_id"]
    ctx_key = items[0]["context_key"]

    # Add `other` as an active organization + workspace operator member
    other_user_id = other.get("/api/v1/me").json()["id"]
    with app.state.database.begin() as db:
        ws = db.get(Workspace, workspace_id)
        if db.get(OrganizationMember, (ws.organization_id, other_user_id)) is None:
            db.add(OrganizationMember(organization_id=ws.organization_id, user_id=other_user_id, role="member"))
        if db.get(Member, (workspace_id, other_user_id)) is None:
            db.add(Member(workspace_id=workspace_id, user_id=other_user_id, role="member"))

    # Personal connection is private by default
    r_priv = other.get(base + "/account-resources")
    assert r_priv.status_code == 200, r_priv.text
    assert r_priv.json()["resources"] == []
    assert other.post(base + "/chat", json={
        "question": "Unauthorized access attempt",
        "account_resource_id": ctx_key,
        "new_conversation": True,
    }).status_code == 403

    # Project-scoped share
    proj = owner.post(base + "/projects", json={"name": "Shared Project"}).json()
    share_proj = owner.post(f"{base}/connections/v31/{connection_id}/share", json={
        "subject_scope": "PROJECT",
        "project_id": proj["id"],
        "resource_id": resource_id,
        "permitted_operations": ["github.account.repository.read"],
    })
    assert share_proj.status_code == 200
    assert len(other.get(base + "/account-resources").json()["resources"]) == 1
    assert other.post(f"{root}/repositories/file", json=FILE).status_code == 200

    # Revoking project share denies other again
    share_id = share_proj.json()["grant_id"]
    assert owner.post(f"{base}/connections/v31/{connection_id}/shares/{share_id}/revoke").status_code == 200
    assert other.get(base + "/account-resources").json()["resources"] == []

    # Organization-scoped share
    share_org = owner.post(f"{base}/connections/v31/{connection_id}/share", json={
        "subject_scope": "ORGANIZATION",
        "resource_id": resource_id,
        "permitted_operations": ["github.account.repository.read"],
    })
    assert share_org.status_code == 200
    assert len(other.get(base + "/account-resources").json()["resources"]) == 1

    # Revoking owner's source grant invalidates organization share too
    owner_grant_id = items[0]["grant_id"]
    assert owner.post(f"{base}/connections/v31/{connection_id}/shares/{owner_grant_id}/revoke").status_code == 200
    assert other.get(base + "/account-resources").json()["resources"] == []


def test_restore_generation_quarantine_and_invalid_grant_fail_closed(isolated, monkeypatch):
    app, owner, root, _state, _calls, _client = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    items = owner.get(base + "/account-resources").json()["resources"]
    connection_id = items[0]["connection_id"]

    # Simulate out-of-DB recovery generation advance (e.g., DB snapshot restored to older state)
    broker = UniversalCredentialBroker(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"])
    new_gen = broker.advance_recovery_generation(reason="snapshot_restore_test")
    assert new_gen >= 2

    # Even though DB row still says CONNECTED with credential_version=1, execution fails closed!
    with pytest.raises(PermissionError, match="RESTORE_QUARANTINED"):
        with app.state.database() as db:
            row = db.get(SelfServiceConnectionRecord, connection_id)
            broker.resolve_for_execution(
                row.credential_ref, workspace_id=row.workspace_id, owner_id=row.owner_id,
                connection_id=row.id, provider_id="github", expected_version=1,
            )
    resp = owner.post(f"{root}/repositories/file", json=FILE)
    assert resp.status_code == 409

    # Missing or corrupted recovery_generation.json while broker_records.json exists must fail closed
    from pathlib import Path
    vault_dir = Path(os.environ["MERCURIVOPS_LOCAL_VAULT_DIR"])
    gen_path = vault_dir / "recovery_generation.json"
    assert gen_path.is_file()
    gen_path.write_text("{corrupt", encoding="utf-8")
    with pytest.raises(PermissionError, match="unreadable"):
        UniversalCredentialBroker(str(vault_dir))
    gen_path.unlink()
    with pytest.raises(PermissionError, match="RESTORE_QUARANTINED"):
        UniversalCredentialBroker(str(vault_dir))


def test_concurrent_revocation_barrier_blocks_midflight_read(isolated, monkeypatch):
    import threading

    app, owner, root, _state, _calls, _client = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    items = owner.get(base + "/account-resources").json()["resources"]
    connection_id = items[0]["connection_id"]
    grant_id = items[0]["grant_id"]

    entered = threading.Event()
    release = threading.Event()
    previous = app.state.github_account_transport

    import httpx

    def barrier_transport(request):
        if "/contents/" in request.url.path:
            entered.set()
            assert release.wait(timeout=10)
        return previous.handle_request(request)

    app.state.github_account_transport = httpx.MockTransport(barrier_transport)

    result_box = {}

    def run_read():
        result_box["resp"] = owner.post(f"{root}/repositories/file", json=FILE)

    worker = threading.Thread(target=run_read)
    worker.start()
    assert entered.wait(timeout=10)
    assert owner.post(f"{base}/connections/v31/{connection_id}/shares/{grant_id}/revoke").status_code == 200
    release.set()
    worker.join(timeout=10)
    assert result_box["resp"].status_code == 403
