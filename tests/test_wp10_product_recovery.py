"""WP-10 Stage B backend tests: durable conversation-workflow links, state_revision, onboarding idempotency."""
from __future__ import annotations

import hashlib
import importlib.util
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from foundation import persistence
from foundation.app import create_app
from foundation.store import (
    AgentRun,
    ChatMessage,
    Conversation,
    ConversationWorkflowLink,
    EngineeringWorkflowRunRecord,
    Member,
    Organization,
    OrganizationMember,
    Project,
    ProjectOnboardingOperation,
    Session,
    User,
    Workspace,
    database,
)
from foundation.v3.workflow_integration import (
    WorkflowIntegrationError,
    _summary_view,
    link_conversation_workflow,
    list_conversation_workflows,
)


def _seed_workspace(factory, *, suffix: str):
    now_ts = int(time.time())
    ws_id = f"ws_{suffix}"
    org_id = f"org_{suffix}"
    user_id = f"usr_{suffix}"
    proj_id = f"prj_{suffix}"
    conv_id = uuid.uuid4().hex
    wf_id = f"wf_{suffix}"
    run_id = f"run_{suffix}"
    token = f"tok_{suffix}_{uuid.uuid4().hex}"
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()

    with factory.begin() as db:
        db.add(User(id=user_id, identity=f"email:{suffix}@example.com", label=suffix, password=None))
        db.add(Organization(id=org_id, name=f"Org {suffix}", kind="PERSONAL"))
        db.flush()
        db.add(OrganizationMember(organization_id=org_id, user_id=user_id, role="owner", status="ACTIVE"))
        db.add(Workspace(id=ws_id, organization_id=org_id, name=f"Workspace {suffix}"))
        db.flush()
        db.add(Member(workspace_id=ws_id, user_id=user_id, role="owner", status="ACTIVE"))
        db.flush()
        db.add(
            Session(
                id=token_hash,
                user_id=user_id,
                expires=now_ts + 3600,
                github_token=None,
                auth_method="local",
                created_at=now_ts,
                auth_version=0,
            )
        )
        proj = Project(
            id=proj_id,
            workspace_id=ws_id,
            name=f"Project {suffix}",
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(proj)
        conv = Conversation(
            id=conv_id,
            workspace_id=ws_id,
            user_id=user_id,
            repository_id=None,
            project_id=proj_id,
            title=f"Conv {suffix}",
            updated_at=now_ts,
        )
        db.add(conv)
        db.flush()
        run = AgentRun(
            id=run_id,
            workspace_id=ws_id,
            user_id=user_id,
            conversation_id=conv_id,
            use_case_id="DX-01",
            agent_role="engineer",
            autonomy_level="L1",
            status="COMPLETED",
            summary="test run",
            created_at=now_ts,
        )
        db.add(run)
        db.flush()
        user_msg = ChatMessage(
            workspace_id=ws_id,
            user_id=user_id,
            repository_id=None,
            project_id=proj_id,
            conversation_id=conv_id,
            role="user",
            text="Investigate CI failure",
        )
        assistant_msg = ChatMessage(
            workspace_id=ws_id,
            user_id=user_id,
            repository_id=None,
            project_id=proj_id,
            conversation_id=conv_id,
            role="assistant",
            text="Investigation complete",
            run_id=run_id,
        )
        db.add_all([user_msg, assistant_msg])
        wf = EngineeringWorkflowRunRecord(
            id=wf_id,
            workspace_id=ws_id,
            project_id=proj_id,
            repository_record_id=f"repo_{suffix}",
            github_repository_id=1001,
            installation_id=2001,
            repository_full_name="org/repo",
            created_by=user_id,
            created_by_role="owner",
            status="AWAITING_APPROVAL",
            objective="Investigate CI failure",
            created_at=now_ts,
            updated_at=now_ts,
        )
        db.add(wf)
        db.flush()
        return {
            "ws_id": ws_id,
            "user_id": user_id,
            "proj_id": proj_id,
            "conv_id": conv_id,
            "wf_id": wf_id,
            "run_id": run_id,
            "user_msg_id": user_msg.id,
            "assistant_msg_id": assistant_msg.id,
            "token": token,
        }


def test_schema_revision_and_migration_ancestry():
    assert persistence.SCHEMA_REVISION == "wp10_001"
    mig_path = Path("migrations/versions/wp10_001_product_recovery.py")
    spec = importlib.util.spec_from_file_location("wp10_001", mig_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "wp10_001"
    assert mod.down_revision == "m41_001"


def test_conversation_workflow_link_tenant_isolation_and_null_uniqueness(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'wp10_links.db'}"
    app = create_app(database_url=db_url)
    factory = app.state.database
    a = _seed_workspace(factory, suffix="a")
    b = _seed_workspace(factory, suffix="b")

    with factory.begin() as db:
        # Cross-workspace conversation rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            link_conversation_workflow(
                db,
                workspace_id=a["ws_id"],
                conversation_id=b["conv_id"],
                workflow_id=a["wf_id"],
                project_id=a["proj_id"],
                created_by=a["user_id"],
            )
        assert exc.value.code == "CONVERSATION_NOT_FOUND"

        # Cross-workspace project rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            link_conversation_workflow(
                db,
                workspace_id=a["ws_id"],
                conversation_id=a["conv_id"],
                workflow_id=a["wf_id"],
                project_id=b["proj_id"],
                created_by=a["user_id"],
            )
        assert exc.value.code == "PROJECT_NOT_FOUND"

        # Cross-workspace workflow rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            link_conversation_workflow(
                db,
                workspace_id=a["ws_id"],
                conversation_id=a["conv_id"],
                workflow_id=b["wf_id"],
                project_id=a["proj_id"],
                created_by=a["user_id"],
            )
        assert exc.value.code == "WORKFLOW_NOT_FOUND"

        # Cross-conversation message rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            link_conversation_workflow(
                db,
                workspace_id=a["ws_id"],
                conversation_id=a["conv_id"],
                workflow_id=a["wf_id"],
                project_id=a["proj_id"],
                created_by=a["user_id"],
                user_message_id=b["user_msg_id"],
            )
        assert exc.value.code == "MESSAGE_SCOPE_MISMATCH"

        # Cross-workspace agent run rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            link_conversation_workflow(
                db,
                workspace_id=a["ws_id"],
                conversation_id=a["conv_id"],
                workflow_id=a["wf_id"],
                project_id=a["proj_id"],
                created_by=a["user_id"],
                agent_run_id=b["run_id"],
            )
        assert exc.value.code == "AGENT_RUN_SCOPE_MISMATCH"

        # Valid linked creation + idempotent reconciliation of assistant_message_id & agent_run_id.
        link1 = link_conversation_workflow(
            db,
            workspace_id=a["ws_id"],
            conversation_id=a["conv_id"],
            workflow_id=a["wf_id"],
            project_id=a["proj_id"],
            created_by=a["user_id"],
            user_message_id=a["user_msg_id"],
        )
        link2 = link_conversation_workflow(
            db,
            workspace_id=a["ws_id"],
            conversation_id=a["conv_id"],
            workflow_id=a["wf_id"],
            project_id=a["proj_id"],
            created_by=a["user_id"],
            user_message_id=a["user_msg_id"],
            assistant_message_id=a["assistant_msg_id"],
            agent_run_id=a["run_id"],
        )
        assert link1.id == link2.id
        assert link2.assistant_message_id == a["assistant_msg_id"]
        assert link2.agent_run_id == a["run_id"]

        # Valid unlinked (user_message_id=None) creation is also idempotent.
        u1 = link_conversation_workflow(
            db,
            workspace_id=a["ws_id"],
            conversation_id=a["conv_id"],
            workflow_id=a["wf_id"],
            project_id=a["proj_id"],
            created_by=a["user_id"],
            user_message_id=None,
        )
        u2 = link_conversation_workflow(
            db,
            workspace_id=a["ws_id"],
            conversation_id=a["conv_id"],
            workflow_id=a["wf_id"],
            project_id=a["proj_id"],
            created_by=a["user_id"],
            user_message_id=None,
        )
        assert u1.id == u2.id

        # Database-level partial unique index rejects duplicate NULL user_message_id rows.
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(
                    ConversationWorkflowLink(
                        id=f"cwl_dup_{uuid.uuid4().hex[:8]}",
                        workspace_id=a["ws_id"],
                        conversation_id=a["conv_id"],
                        user_message_id=None,
                        project_id=a["proj_id"],
                        workflow_id=a["wf_id"],
                        created_by=a["user_id"],
                        created_at=int(time.time()),
                        updated_at=int(time.time()),
                    )
                )
                db.flush()

        # Database-level partial unique index rejects duplicate non-NULL user_message_id rows.
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(
                    ConversationWorkflowLink(
                        id=f"cwl_dup_{uuid.uuid4().hex[:8]}",
                        workspace_id=a["ws_id"],
                        conversation_id=a["conv_id"],
                        user_message_id=a["user_msg_id"],
                        project_id=a["proj_id"],
                        workflow_id=a["wf_id"],
                        created_by=a["user_id"],
                        created_at=int(time.time()),
                        updated_at=int(time.time()),
                    )
                )
                db.flush()

        # State revision exposed in summary view.
        wf_row = db.get(EngineeringWorkflowRunRecord, a["wf_id"])
        assert wf_row.state_revision == 1
        assert _summary_view(wf_row)["state_revision"] == 1

        # Cross-workspace list rejected.
        with pytest.raises(WorkflowIntegrationError) as exc:
            list_conversation_workflows(db, workspace_id=a["ws_id"], conversation_id=b["conv_id"])
        assert exc.value.code == "CONVERSATION_NOT_FOUND"


def test_transcript_and_conversation_workflows_http_contracts(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'wp10_http.db'}"
    app = create_app(database_url=db_url)
    factory = app.state.database
    a = _seed_workspace(factory, suffix="ha")
    b = _seed_workspace(factory, suffix="hb")

    with factory.begin() as db:
        link_conversation_workflow(
            db,
            workspace_id=a["ws_id"],
            conversation_id=a["conv_id"],
            workflow_id=a["wf_id"],
            project_id=a["proj_id"],
            created_by=a["user_id"],
            user_message_id=a["user_msg_id"],
            assistant_message_id=a["assistant_msg_id"],
            agent_run_id=a["run_id"],
        )

    client = TestClient(app)
    client.cookies.set("mercurivops_session", a["token"])

    msg_res = client.get(f"/workspaces/{a['ws_id']}/conversations/{a['conv_id']}/messages")
    assert msg_res.status_code == 200
    items = msg_res.json()["items"]
    assert len(items) == 2
    assert items[0]["id"] == a["user_msg_id"]
    assert items[0]["message_id"] == a["user_msg_id"]
    assert items[0]["role"] == "user"
    assert items[0]["workflow_links"][0]["workflow_id"] == a["wf_id"]
    assert items[1]["id"] == a["assistant_msg_id"]
    assert items[1]["run_id"] == a["run_id"]
    assert items[1]["workflow_links"][0]["workflow_id"] == a["wf_id"]

    wf_res = client.get(f"/workspaces/{a['ws_id']}/conversations/{a['conv_id']}/workflows")
    assert wf_res.status_code == 200
    wf_body = wf_res.json()
    assert len(wf_body["items"]) == 1
    assert wf_body["items"][0]["workflow_id"] == a["wf_id"]
    assert wf_body["items"][0]["workflow"]["state_revision"] == 1
    assert wf_body["write_execution_enabled"] is False

    # Cross-workspace conversation access blocked.
    cross_res = client.get(f"/workspaces/{a['ws_id']}/conversations/{b['conv_id']}/workflows")
    assert cross_res.status_code == 404


def test_project_onboarding_idempotency_conflict_and_retry(tmp_path, monkeypatch):
    authorized = {"enabled": False}

    def fake_resources(_session, _workspace_id):
        if not authorized["enabled"]:
            return []
        return [
            {
                "connection_id": "conn_1",
                "resource_id": "res_1",
                "repository_name": "org/demo",
            }
        ]

    from foundation import app as app_module

    orig_installer = app_module.install_github_account_routes

    def wrapped_installer(*args, **kwargs):
        result = orig_installer(*args, **kwargs)
        result.resources = fake_resources
        return result

    monkeypatch.setattr(app_module, "install_github_account_routes", wrapped_installer)

    db_url = f"sqlite:///{tmp_path / 'wp10_onboard.db'}"
    app = create_app(database_url=db_url)
    factory = app.state.database
    a = _seed_workspace(factory, suffix="oa")

    client = TestClient(app)
    client.cookies.set("mercurivops_session", a["token"])
    client.headers["Origin"] = "http://127.0.0.1:3000"
    url = f"/workspaces/{a['ws_id']}/projects/onboard-account-repository"

    # First attempt fails at repository authorization precheck (403) -> NO orphaned Project created (WP10-AUD-06).
    r1 = client.post(
        url,
        json={
            "operation_key": "onboard_key_0001",
            "name": "Demo Project",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert r1.status_code == 403
    assert "Authorize this repository" in r1.text
    with factory() as db:
        assert db.query(ProjectOnboardingOperation).filter_by(operation_key="onboard_key_0001").count() == 0
        assert db.query(Project).filter_by(workspace_id=a["ws_id"]).count() == 1  # seed only

    # Whitespace-padded short operation_key rejected after stripping (WP10-AUD-05).
    ws_short = client.post(
        url,
        json={
            "operation_key": "       x",
            "name": "Demo Project",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert ws_short.status_code == 422

    # Authorize repository and run with SAME operation key -> creates Project and attaches source.
    authorized["enabled"] = True
    r2 = client.post(
        url,
        json={
            "operation_key": "onboard_key_0001",
            "name": "Demo Project",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["status"] == "SOURCE_ATTACHED"
    created_project_id = body2["project_id"]
    assert body2["reused"] is False

    # Same key with different payload -> 409 Conflict.
    conflict = client.post(
        url,
        json={
            "operation_key": "onboard_key_0001",
            "name": "Different Name",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert conflict.status_code == 409

    # Replaying completed operation returns reused=True with same project and source.
    r3 = client.post(
        url,
        json={
            "operation_key": "onboard_key_0001",
            "name": "Demo Project",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert r3.status_code == 200
    body3 = r3.json()
    assert body3["project_id"] == created_project_id
    assert body3["source_id"] == body2["source_id"]
    assert body3["reused"] is True

    # A distinct operation key intentionally creates a second project even with same name/repo.
    r4 = client.post(
        url,
        json={
            "operation_key": "onboard_key_0002",
            "name": "Demo Project",
            "connection_id": "conn_1",
            "resource_id": "res_1",
            "label": "org/demo",
        },
    )
    assert r4.status_code == 200
    assert r4.json()["project_id"] != created_project_id
    with factory() as db:
        assert db.query(Project).filter_by(workspace_id=a["ws_id"]).count() == 3


def test_p73_workflow_routes_count_preserved():
    src = Path("foundation/v3/workflow_routes.py").read_text(encoding="utf-8")
    # Static invariant: do not add routes to workflow_routes.py.
    assert src.count("@router.") == 7


def test_ensure_schema_columns_adds_state_revision(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'wp10_upgrade.db'}"
    engine, _ = database(db_url)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE engineering_workflow_runs (id VARCHAR PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE chat_messages (id INTEGER PRIMARY KEY)"))
    from foundation.store import ensure_schema_columns

    ensure_schema_columns(engine)
    with engine.connect() as conn:
        cols = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(engineering_workflow_runs)").fetchall()}
    assert "state_revision" in cols


def test_wp10_1_state_revision_server_default_and_composite_cursor(tmp_path):
    # WP10-AUD-01: ORM column carries server_default="1" matching wp10_001 migration.
    col = EngineeringWorkflowRunRecord.__table__.c.state_revision
    assert col.server_default is not None
    assert str(col.server_default.arg) == "1"

    # WP10-AUD-02: deterministic composite cursor across links sharing the exact same created_at.
    db_url = f"sqlite:///{tmp_path / 'wp10_1_cursor.db'}"
    app = create_app(database_url=db_url)
    factory = app.state.database
    a = _seed_workspace(factory, suffix="cur")
    same_ts = int(time.time())

    with factory.begin() as db:
        for idx, link_id in enumerate(("cwl_a_001", "cwl_a_002", "cwl_a_003")):
            wf_id = f"wf_cur_{idx}"
            db.add(
                EngineeringWorkflowRunRecord(
                    id=wf_id,
                    workspace_id=a["ws_id"],
                    project_id=a["proj_id"],
                    repository_record_id=f"repo_cur_{idx}",
                    github_repository_id=1000 + idx,
                    installation_id=2000 + idx,
                    repository_full_name="org/repo",
                    created_by=a["user_id"],
                    created_by_role="owner",
                    status="AWAITING_APPROVAL",
                    objective=f"obj {idx}",
                    created_at=same_ts,
                    updated_at=same_ts,
                )
            )
            db.flush()
            db.add(
                ConversationWorkflowLink(
                    id=link_id,
                    workspace_id=a["ws_id"],
                    conversation_id=a["conv_id"],
                    user_message_id=a["user_msg_id"],
                    project_id=a["proj_id"],
                    workflow_id=wf_id,
                    created_by=a["user_id"],
                    created_at=same_ts,
                    updated_at=same_ts,
                )
            )

    client = TestClient(app)
    client.cookies.set("mercurivops_session", a["token"])
    p1 = client.get(f"/workspaces/{a['ws_id']}/conversations/{a['conv_id']}/workflows?limit=2")
    assert p1.status_code == 200
    b1 = p1.json()
    assert len(b1["items"]) == 2
    assert b1["next_cursor"] == f"{same_ts}:cwl_a_002"

    p2 = client.get(
        f"/workspaces/{a['ws_id']}/conversations/{a['conv_id']}/workflows?limit=2&before={b1['next_cursor']}"
    )
    assert p2.status_code == 200
    b2 = p2.json()
    assert [item["link_id"] for item in b2["items"]] == ["cwl_a_001"]
    assert b2["next_cursor"] is None

    seen = [i["link_id"] for i in b1["items"]] + [i["link_id"] for i in b2["items"]]
    assert seen == ["cwl_a_003", "cwl_a_002", "cwl_a_001"]

    bad_cursor = client.get(
        f"/workspaces/{a['ws_id']}/conversations/{a['conv_id']}/workflows?before=not-a-cursor"
    )
    assert bad_cursor.status_code == 422
