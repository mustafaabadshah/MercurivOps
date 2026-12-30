"""An owner can close prepared changes they do not want. Nothing reaches GitHub, and they cannot come back."""
import json

from foundation.store import GitHubProposalRecord, Member
from tests.test_chat_plan_changes import (  # noqa: F401
    _approval,
    _approve,
    _change,
    _execute,
    _post,
    _shown,
    _untouched,
    chat,
    world,
)


def _prepared(chat):  # noqa: F811
    chat.digest = _approve(chat).json()["digest"]
    chat.send()
    [proposal] = _shown(chat)
    return proposal


def test_dismissed_changes_cannot_be_approved_or_opened(chat):  # noqa: F811
    proposal = _prepared(chat)
    closed = _post(chat, proposal, "dismiss")
    assert closed.status_code == 200, closed.text
    assert closed.json() == {"status": "DISMISSED"}
    assert _shown(chat)[0]["status"] == "DISMISSED"
    assert _approval(chat) is None  # no "your approval expired" notice for changes that were closed on purpose
    assert _post(chat, proposal, "approve").status_code == 409
    assert _execute(chat, proposal).status_code == 409
    assert _post(chat, proposal, "dismiss").status_code == 409
    assert _untouched(chat)


def test_an_opened_pull_request_cannot_be_dismissed(chat):  # noqa: F811
    proposal = _prepared(chat)
    assert _post(chat, proposal, "approve").status_code == 200
    assert _execute(chat, proposal).status_code == 200
    assert _post(chat, proposal, "dismiss").status_code == 409
    assert _shown(chat)[0]["status"] == "EXECUTED"


def test_only_an_owner_can_dismiss(chat):  # noqa: F811
    proposal = _prepared(chat)
    _change(chat, Member, (chat.wid, chat.uid), role="viewer")
    assert _post(chat, proposal, "dismiss").status_code in {403, 404}
    _change(chat, Member, (chat.wid, chat.uid), role="owner")
    assert _shown(chat)[0]["status"] == "PROPOSED"


def test_a_dismissed_change_is_not_warned_about_in_other_chats(chat):  # noqa: F811
    proposal = _prepared(chat)
    with chat.app.state.database() as db:
        row = db.get(GitHubProposalRecord, proposal["id"])
        copy = {column.name: getattr(row, column.name) for column in GitHubProposalRecord.__table__.columns}
        copy.update(id="other-change", approval_digest=None, status="DISMISSED", proposal_json=json.dumps(
            {**json.loads(row.proposal_json), "conversation_id": "another-chat", "title": "Add a route"}))
        db.add(GitHubProposalRecord(**copy))
        db.commit()
    assert _shown(chat)[0]["overlaps"] == []


def test_approved_changes_that_were_not_opened_can_still_be_dismissed(chat):  # noqa: F811
    proposal = _prepared(chat)
    assert _post(chat, proposal, "approve").status_code == 200
    assert _post(chat, proposal, "dismiss").status_code == 200
    assert _execute(chat, proposal).status_code == 409
    assert _untouched(chat)


def test_expired_changes_can_be_cleared_away(chat):  # noqa: F811
    proposal = _prepared(chat)
    with chat.app.state.database() as db:
        row = db.get(GitHubProposalRecord, proposal["id"])
        row.proposal_json = json.dumps({**json.loads(row.proposal_json), "expires_at": 1})
        db.commit()
    assert _shown(chat)[0]["status"] == "EXPIRED"
    assert _post(chat, proposal, "dismiss").status_code == 200
    assert _shown(chat)[0]["status"] == "DISMISSED" and _approval(chat) is None
    assert _untouched(chat)
