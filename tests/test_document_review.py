import json

import pytest
from m41_uch_fixture import attach_csrf, make_m41_env, new_client, register

from foundation.document_review import DocumentReviewInput, advance_review, start_review


def test_document_review_checkpoint_checks_actual_text():
    body = DocumentReviewInput(plan_id="p1", document="Introduction\nFAQ\nNext steps",
                               required_phrases=["FAQ", "Owner"], minimum_words=4)
    paused = start_review("source", body)
    assert paused["status"] == "INTERRUPTED"
    assert paused["results"] == [{"kind": "contains", "expected": "FAQ", "passed": True, "observed": None}]
    completed = advance_review(paused)
    assert completed["status"] == "COMPLETED"
    assert completed["verdict"] == "FAIL"
    assert [result["passed"] for result in completed["results"]] == [True, False, True]
    assert advance_review(completed) == completed
    with pytest.raises(ValueError):
        start_review("source", DocumentReviewInput(plan_id="p1", document="Text"))


def test_document_review_persists_and_continues_after_reopening(tmp_path, monkeypatch):
    from foundation.store import AgentRun, Conversation

    env = make_m41_env(tmp_path, monkeypatch)
    with new_client(env) as client:
        owner = register(client, email="document-review@example.test", workspace_name="Document review")
        wid, uid = owner["workspace_id"], owner["user_id"]
        with env.app.state.database() as db:
            db.add(Conversation(id="review-chat", workspace_id=wid, user_id=uid, title="Guide", updated_at=1))
            db.flush()
            db.add(AgentRun(id="source-run", workspace_id=wid, user_id=uid, use_case_id="chat",
                            agent_role="supervisor", autonomy_level="L0", status="COMPLETED", summary="Guide",
                            created_at=1, conversation_id="review-chat",
                            result_json=json.dumps({"drafted_plans": [{"plan_id": "p1"}]})))
            db.commit()
        path = f"/api/v1/workspaces/{wid}/conversations/review-chat/runs/source-run/document-review"
        created = client.post(path, json={"plan_id": "p1", "document": "Guide FAQ and next steps",
                                          "required_phrases": ["FAQ", "next steps"], "minimum_words": 5})
        assert created.status_code == 200, created.text
        review = created.json()
        assert review["status"] == "INTERRUPTED"
        assert len(review["results"]) == 1
        assert "document" not in review
        cookies = client.cookies
    with new_client(env) as client:
        client.cookies.update(cookies)
        attach_csrf(client)
        restored = client.get(path, params={"plan_id": "p1"})
        assert restored.status_code == 200, restored.text
        assert restored.json() == review
        resume_path = f'{path}/{review["id"]}/continue'
        completed = client.post(resume_path)
        assert completed.status_code == 200, completed.text
        assert completed.json()["verdict"] == "PASS"
        assert len(completed.json()["results"]) == 3
        assert client.post(resume_path).json() == completed.json()
        chat_runs = client.get(f"/api/v1/workspaces/{wid}/conversations/review-chat/runs").json()
        assert [run["id"] for run in chat_runs] == ["source-run"]
