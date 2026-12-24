import json

from m41_uch_fixture import make_m41_env, new_client, register


def test_workspace_runs_include_recorded_plan_details(tmp_path, monkeypatch):
    from foundation.store import AgentRun, Conversation, GraphRunEvent

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        owner = register(client, email="plan-view@example.test", workspace_name="Plan view")
        wid, uid = owner["workspace_id"], owner["user_id"]
        with env.app.state.database() as db:
            db.add(Conversation(id="plan-chat", workspace_id=wid, user_id=uid, title="Outline", updated_at=1))
            db.flush()
            db.add(AgentRun(id="plan-run", workspace_id=wid, user_id=uid, use_case_id="chat",
                            agent_role="supervisor", autonomy_level="L0", status="COMPLETED",
                            summary="Outline", created_at=1, conversation_id="plan-chat",
                            result_json=json.dumps({"drafted_plans": [{"plan_id": "p1", "revision": 1,
                                "status": "DRAFT", "steps": ["Review"], "objective": "Write a guide",
                                "acceptance_criteria": ["Include a FAQ"], "dependencies": ["Outline"],
                                "source_references": ["guide.md"], "unknowns": ["Owner"]}]})))
            db.flush()
            db.add(GraphRunEvent(run_id="plan-run", sequence=1, kind="plan_created", timestamp_ms=1,
                                 payload_json=json.dumps({"plan_id": "p1", "revision": 2, "summary": "Outline",
                                                          "status": "PENDING_APPROVAL"})))
            db.add(GraphRunEvent(run_id="plan-run", sequence=2, kind="plan_updated", timestamp_ms=2,
                                 payload_json=json.dumps({"plan_id": "p1", "revision": 1, "status": "DRAFT"})))
            db.add(GraphRunEvent(run_id="plan-run", sequence=3, kind="plan_created", timestamp_ms=3,
                                 payload_json=json.dumps({"plan_id": "p2", "approval_required": True})))
            db.add(AgentRun(id="long-run", workspace_id=wid, user_id=uid, use_case_id="chat",
                            agent_role="supervisor", autonomy_level="L0", status="COMPLETED",
                            summary="Long outline", created_at=0, conversation_id="plan-chat"))
            db.flush()
            db.add_all(GraphRunEvent(run_id="long-run", sequence=i, kind="plan_updated", timestamp_ms=i,
                                     payload_json=json.dumps({"plan_id": "long-plan", "revision": i}))
                       for i in range(1, 106))
            db.commit()
        response = client.get(f"/api/v1/workspaces/{wid}/runs")
        assert response.status_code == 200, response.text
        plans = response.json()[0]["drafted_plans"]
        assert plans == [{"plan_id": "p1", "revision": 2,
            "summary": "Outline", "status": "PENDING_APPROVAL", "steps": ["Review"], "objective": "Write a guide",
            "acceptance_criteria": ["Include a FAQ"], "dependencies": ["Outline"],
            "source_references": ["guide.md"], "unknowns": ["Owner"]},
            {"plan_id": "p2", "status": "APPROVAL_REQUIRED_AT_CREATION"}]
        snapshot = client.get(f"/api/v1/workspaces/{wid}/conversations/plan-chat/runs/plan-run/events")
        assert snapshot.status_code == 200, snapshot.text
        assert snapshot.json()["drafted_plans"] == plans
        long_run = next(row for row in response.json() if row["id"] == "long-run")
        assert long_run["drafted_plans"][0]["revision"] == 105
        long_snapshot = client.get(f"/api/v1/workspaces/{wid}/conversations/plan-chat/runs/long-run/events")
        assert long_snapshot.status_code == 200
        assert long_snapshot.json()["drafted_plans"][0]["revision"] == 105
