"""The goal a chat is working on, so closing the tab does not lose it.

Only the request is kept here. Whether a step is done is read from the proposal, the app and the alert settings.
"""
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.store import ChatGoalRecord


class AutoApprove(BaseModel):
    on: bool


class GoalRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    asked_at: int | None = Field(default=None, ge=0)  # a new chat is saved only after its first reply


def install_goal_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                        conversation_of: Callable, now: Callable[[], int], record_audit: Callable) -> None:
    base = "/workspaces/{workspace_id}/conversations/{conversation_id}/goal"

    def mine(db, session, workspace_id: str, conversation_id: str):
        conversation = conversation_of(db, session, workspace_id, conversation_id)
        if not conversation.project_id:
            raise HTTPException(409, "This chat has no project.")
        authorize_owner(db, session, workspace_id, conversation.project_id)
        return conversation

    def view(row: ChatGoalRecord | None) -> dict[str, Any]:
        return {"goal": row and {"text": row.text, "trained": row.trained, "project_id": row.project_id,
                                 "asked_at": row.updated_at}}

    @router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/auto-approve")
    def auto_approve(workspace_id: str, conversation_id: str, body: AutoApprove,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Keeps who turned Auto-approve on or off, and when. The approvals it gives are marked one by one."""
        conversation = mine(db, session, workspace_id, conversation_id)
        record_audit(db, workspace_id, session.user_id, "chat.auto_approve", conversation.id, "allowed",
                     "on" if body.on else "off", conversation_id=conversation.id)
        db.commit()
        return {"on": body.on}

    @router.get(base)
    def goal_read(workspace_id: str, conversation_id: str,
                  session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        conversation = conversation_of(db, session, workspace_id, conversation_id)
        if not conversation.project_id:
            return view(None)
        row = db.get(ChatGoalRecord, mine(db, session, workspace_id, conversation_id).id)
        return view(row if row and row.project_id == conversation.project_id else None)

    @router.put(base)
    def goal_save(workspace_id: str, conversation_id: str, body: GoalRequest,
                  session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        conversation = mine(db, session, workspace_id, conversation_id)
        row = db.merge(ChatGoalRecord(
            conversation_id=conversation.id, workspace_id=workspace_id, project_id=conversation.project_id,
            text=body.text, trained=None, updated_at=min(body.asked_at or now(), now())))
        db.commit()
        return view(row)
