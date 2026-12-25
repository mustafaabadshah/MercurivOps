"""Approving a chat plan records a real, bound decision; anything stale or unauthorized is refused."""
import json

import pytest
from m41_uch_fixture import make_m41_env, new_client, register
from sqlalchemy import select

from foundation import plans
from foundation.app import _documents_evidence_revision
from foundation.approval_binding import ApprovalBindingError, validate_plan_approval_binding
from foundation.store import (
    AgentRun,
    AuditEvent,
    Conversation,
    GraphRunEvent,
    Member,
    Plan,
    Project,
    ProjectSourceRecord,
    Repository,
)

CHAT = "c" * 32
DIGEST = "d" * 64
DOCS = [{"path": "app.py", "blob": "b1", "text": "app.run(debug=True)\n"}]


class _Doc:
    path, blob, text = "app.py", "b1", "app.run(debug=True)\n"


@pytest.fixture
def world(tmp_path, monkeypatch):
    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        owner = register(client, email="approve@example.test", workspace_name="Approve")
        wid, uid = owner["workspace_id"], owner["user_id"]
        evidence = _documents_evidence_revision([_Doc])
        with env.app.state.database() as db:
            db.add(Project(id="p", workspace_id=wid, name="P", active_source_id=None, created_at=1, updated_at=1))
            db.flush()
            db.add(ProjectSourceRecord(id="s", project_id="p", workspace_id=wid, source_type="git_repository",
                                       label=env.harness.full_name, provider="github", commit_sha=env.head,
                                       snapshot_json=json.dumps(DOCS), created_at=1, updated_at=1))
            # As left by Open Connector registration: granted, never file-indexed.
            db.add(Repository(id="r" * 32, workspace_id=wid, connected_by=uid, github_id=env.harness.repository_id,
                              installation_id=env.harness.installation_id, name=env.harness.full_name,
                              commit=env.head, needs_index=True))
            db.add(Conversation(id=CHAT, workspace_id=wid, user_id=uid, title="Plan", updated_at=1, project_id="p"))
            db.flush()
            db.get(Project, "p").active_source_id = "s"
            db.add(AgentRun(id="run", workspace_id=wid, user_id=uid, use_case_id="chat", agent_role="supervisor",
                            autonomy_level="L2", status="COMPLETED", summary="Plan", created_at=1,
                            conversation_id=CHAT, result_json="{}"))
            db.flush()
            db.add(GraphRunEvent(run_id="run", sequence=1, kind="plan_created", timestamp_ms=1, payload_json=json.dumps({
                "plan_id": "plan-1", "digest": DIGEST, "summary": "Turn off debug (R1)", "approval_required": True,
                "steps": [{"id": "step_1", "title": "Set debug=False in app.py", "depends_on": []}],
                "base_commit": env.head, "evidence_revision": evidence})))
            db.commit()
        env.client, env.wid, env.uid, env.evidence = client, wid, uid, evidence
        env.url = f"/api/v1/workspaces/{wid}/conversations/{CHAT}/runs/run/plans/plan-1/approve"
        yield env


def _approve(env, digest=DIGEST):
    return env.client.post(env.url, json={"digest": digest})


def _plans(env):
    with env.app.state.database() as db:
        return list(db.scalars(select(Plan)))


def _change(env, model, key, **values):
    with env.app.state.database() as db:
        row = db.get(model, key)
        for name, value in values.items():
            setattr(row, name, value)
        db.commit()


def _binding(env, **overrides):
    with env.app.state.database() as db:
        repo = db.get(Repository, "r" * 32)
        return validate_plan_approval_binding(db.get(Plan, "plan-1"), **{
            "workspace_id": env.wid, "repository_record_id": repo.id, "repository_name": repo.name,
            "project_id": "p", "actor_id": env.uid, "actor_role": "owner", "commit_sha": env.head,
            "evidence_revision": env.evidence, "repo": repo, **overrides})


def test_approval_is_recorded_once_and_accepted_by_the_execution_check(world):
    first = _approve(world)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "approved"
    assert first.json()["steps"][0]["title"] == "Set debug=False in app.py"
    assert _approve(world).json()["digest"] == first.json()["digest"]

    [row] = _plans(world)
    assert (row.approved_by, row.repository_id) == (world.uid, "r" * 32)
    assert _binding(world)["plan_digest"] == first.json()["digest"]
    with world.app.state.database() as db:
        assert len(list(db.scalars(select(AuditEvent).where(AuditEvent.action == "plan.approve")))) == 1
    shown = world.client.get(f"/api/v1/workspaces/{world.wid}/conversations/{CHAT}/runs/run/events").json()
    assert shown["drafted_plans"][0]["status"] == "APPROVED"
    assert world.harness.pulls == {} and len(world.harness.branches) == 1


def test_a_changed_plan_or_unknown_plan_is_refused(world):
    assert _approve(world, "e" * 64).status_code == 409
    assert world.client.post(world.url.replace("plan-1", "plan-2"), json={"digest": DIGEST}).status_code == 404
    assert _plans(world) == []


@pytest.mark.parametrize(("model", "key", "values", "status"), [
    (Repository, "r" * 32, {"commit": "c" * 40}, 409),
    (ProjectSourceRecord, "s", {"snapshot_json": json.dumps([{**DOCS[0], "blob": "b2"}])}, 409),
    (ProjectSourceRecord, "s", {"label": "someone/else"}, 409),
    (Repository, "r" * 32, {"revoked": True}, 403),
    (AgentRun, "run", {"status": "ACTIVE"}, 409),
])
def test_changed_code_lost_access_or_a_running_turn_is_refused(world, model, key, values, status):
    _change(world, model, key, **values)
    response = _approve(world)
    assert response.status_code == status, response.text
    assert _plans(world) == []


def test_newer_commits_on_github_are_refused(world):
    world.harness.branches[world.harness.default_branch] = "f" * 40
    response = _approve(world)
    assert response.status_code == 409 and "newer commits" in response.text
    assert _plans(world) == []


def test_emergency_stop_and_non_owners_are_refused(world):
    control = f"/api/v1/workspaces/{world.wid}/control"
    assert world.client.put(control, json={"kill_switch_state": "emergency_halt"}).status_code == 200
    assert _approve(world).status_code == 423
    assert world.client.put(control, json={"kill_switch_state": "normal"}).status_code == 200
    _change(world, Member, (world.wid, world.uid), role="viewer")
    assert _approve(world).status_code in {403, 404}
    assert _plans(world) == []


def test_another_account_cannot_approve(world):
    with new_client(world) as other:
        register(other, email="other@example.test", workspace_name="Other")
        assert other.post(world.url, json={"digest": DIGEST}).status_code == 404
    assert _plans(world) == []


def test_an_expired_approval_is_not_renewed_and_a_later_push_cancels_it(world):
    assert _approve(world).status_code == 200
    _change(world, Repository, "r" * 32, head_epoch=1)
    with pytest.raises(ApprovalBindingError):
        _binding(world)
    _change(world, Repository, "r" * 32, head_epoch=0)
    [row] = _plans(world)
    _change(world, Plan, "plan-1", approved_at=row.approved_at - plans.APPROVAL_TTL)
    response = _approve(world)
    assert response.status_code == 409 and "expired" in response.text
    shown = world.client.get(f"/api/v1/workspaces/{world.wid}/conversations/{CHAT}/runs/run/events").json()
    assert shown["drafted_plans"][0]["status"] == "APPROVAL_EXPIRED"


def test_a_chat_plan_cannot_run_through_the_built_in_step_runner(world):
    digest = _approve(world).json()["digest"]
    response = world.client.post(f"/api/v1/workspaces/{world.wid}/plans/plan-1/advance",
                                 json={"digest": digest, "position": 0})
    assert response.status_code == 409
