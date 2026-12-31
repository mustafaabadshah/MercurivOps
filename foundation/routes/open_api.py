"""The one API for other UIs. Its addresses and answers are a promise: docs/api/open_api.json shows every one of them.

The workspace comes from the key. With a key, another UI can look, ask, and ask for a change. Approving, merging, running,
stopping, deleting and everything about keys stay in MercurivOps: a key is refused at every address that is not in SCOPES.
"""
import json
import threading
import time
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from foundation.store import AuditEvent, Conversation, Project

BASE = "/open"
SCOPES = {
    ("GET", f"{BASE}/projects"): "projects",
    ("GET", f"{BASE}/projects/{{project_id}}"): "projects",
    ("GET", f"{BASE}/projects/{{project_id}}/changes"): "projects",
    ("POST", f"{BASE}/projects/{{project_id}}/changes"): "change",
    ("POST", f"{BASE}/projects/{{project_id}}/chats"): "chat",
    ("GET", f"{BASE}/chats/{{chat_id}}"): "chat",
    ("POST", f"{BASE}/chats/{{chat_id}}"): "chat",
}
QUESTIONS_A_DAY = 200  # for each key, so a stolen one cannot use up the credit of the AI model
ASKED = "open.question"
_counting = threading.Lock()
_slots = threading.BoundedSemaphore(4)  # answers at the same time for all keys together, so the page always gets its turn


def count_question(factory: Callable, record_audit: Callable, workspace_id: str, key: Any) -> None:
    """Every question of a key is recorded first, and refused after QUESTIONS_A_DAY in 24 hours."""
    with _counting, factory() as db:
        asked = db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.workspace_id == workspace_id, AuditEvent.actor_id == key.principal.principal_id,
            AuditEvent.action == ASKED, AuditEvent.recorded_at > int(time.time()) - 86400))
        if asked >= QUESTIONS_A_DAY:
            raise HTTPException(429, f"This key has asked {QUESTIONS_A_DAY} questions in the last 24 hours. Try again later.")
        record_audit(db, workspace_id, key.principal.principal_id, ASKED, key.principal.credential_id, "allowed", "")
        db.commit()


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=3000)


class OpenProject(BaseModel):
    id: str
    name: str


class OpenApp(BaseModel):
    state: Literal["running", "starting", "stopped", "problem", "unknown"]
    problem: str = Field(description="What is wrong, in one sentence. Empty when nothing is.")
    address: str = Field(description="Opens only on the computer where MercurivOps runs, unless the app is on a server.")
    version: str = Field(description="The commit that runs, or empty.")


class OpenPart(BaseModel):
    name: str
    running: bool


class OpenProjectState(OpenProject):
    app: OpenApp
    beside: list[OpenPart] = Field(description="The app's own Postgres, Redis and background worker.")
    last_backup: int | None = Field(description="When Postgres was last backed up, in seconds since 1970.")
    link: str = Field(description="Opens MercurivOps.")


class OpenChange(BaseModel):
    title: str
    state: Literal["waiting", "opening", "open", "merged", "closed"] = Field(
        description="waiting: the owner must approve it in MercurivOps. opening: approved. open: its pull request is on GitHub.")
    pull_request: str = Field(description="Its address on GitHub, or empty.")
    link: str = Field(description="The chat in MercurivOps where it was prepared.")


class OpenAnswer(BaseModel):
    chat_id: str
    answer: str
    link: str = Field(description="Opens this chat in MercurivOps.")


class OpenRequest(OpenAnswer):
    waiting: bool = Field(description="True when a plan now waits for the owner's approval behind the link. "
                                      "False when the answer asks something back; ask for the change again with more detail.")


class OpenMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class OpenChat(BaseModel):
    id: str
    project_id: str
    title: str
    link: str
    messages: list[OpenMessage] = Field(description="Oldest first, the last 24.")


def app_view(found: dict[str, Any] | None) -> OpenApp:
    """The same reading as ``appPhase`` on the page. Log lines stay in MercurivOps."""
    if not found or found["state"] == "UNAVAILABLE":
        return OpenApp(state="unknown", problem="MercurivOps cannot see the app now.", address="", version="")
    at = {"address": found["url"], "version": found["commit"]}
    if found["state"] == "BUILDING":
        return OpenApp(state="starting", problem="", **at)
    broken = found.get("beside") or {"UNHEALTHY": "The app does not answer.", "STOPPED": "The app stopped unexpectedly.",
                                     "FAILED": "The last version could not be started."}.get(found["state"], "")
    if broken:
        return OpenApp(state="problem", problem=broken, **at)
    return OpenApp(state="running" if found["url"] else "stopped", problem="", **at)


def install_open_api_routes(router: APIRouter, *, auth: Callable, get_db: Callable, membership: Callable, enforce_control: Callable,
                            project_in_workspace: Callable, app_now: Callable, services_now: Callable, changes_of: Callable,
                            chat: Callable, chat_input: Callable, messages_of: Callable, origin: str) -> None:
    """``chat`` is the page's own chat; here it only gets a question or a wish for a change, never an approval."""

    def enter(db, key, *, owner: bool = False) -> str:
        """The key's workspace. A signed-in browser is refused, so no other web page can use this API with its cookie."""
        workspace_id = getattr(key, "scoped_workspace_id", None)
        if not workspace_id:
            raise HTTPException(401, "Use a key from MercurivOps: Authorization: Bearer <key>.")
        membership(db, key, workspace_id, owner=owner)
        enforce_control(db, workspace_id, mutating=owner)
        return workspace_id

    def link(chat_id: str = "") -> str:
        return f"{origin}/" + (f"?conversation={chat_id}" if chat_id else "")

    def own_chat(db, key, workspace_id: str, chat_id: str) -> Conversation:
        row = db.get(Conversation, chat_id)
        if row is None or row.workspace_id != workspace_id or row.api_token_id != key.principal.credential_id:
            raise HTTPException(404, "This key has no such chat.")
        return row

    # shortcut: the answer comes when it is complete, which can take minutes for a change. Stream it when a UI wants to show progress.
    def ask(db, key, workspace_id: str, text: str, **where: Any) -> OpenRequest:
        key.open_chat = True  # read by ``chat``: the project and the chat were checked here, and the answer comes back in parts
        chat_id, answer, problem, waiting = "", "", "", False
        if not _slots.acquire(blocking=False):
            raise HTTPException(429, "Other questions are being answered. Try again in a minute.")
        try:
            for part in chat(workspace_id, chat_input(question=text, **where), key, db):
                kind, _, data = part.partition("\ndata: ")
                if kind == "event: conversation_saved":
                    chat_id = json.loads(data)["conversation_id"]
                elif kind == "event: delta":
                    answer += json.loads(data)
                elif kind == "event: plan":
                    waiting = True
                elif kind == "event: error":
                    problem = json.loads(data)
        except HTTPException as error:
            reason = error.detail.get("reason") if isinstance(error.detail, dict) else error.detail
            raise HTTPException(error.status_code, reason) from None
        finally:
            _slots.release()
        if problem or not answer:
            raise HTTPException(502, problem or "The AI model gave no answer. Try again.")
        return OpenRequest(chat_id=chat_id, answer=answer, link=link(chat_id), waiting=waiting)

    @router.get(f"{BASE}/projects", tags=["open"])
    def open_projects(key: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]) -> list[OpenProject]:
        workspace_id = enter(db, key)
        return [OpenProject(id=row.id, name=row.name) for row in db.scalars(
            select(Project).where(Project.workspace_id == workspace_id).order_by(Project.updated_at.desc()))]

    @router.get(f"{BASE}/projects/{{project_id}}", tags=["open"])
    def open_project(project_id: str, key: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]) -> OpenProjectState:
        workspace_id = enter(db, key)
        project = project_in_workspace(db, workspace_id, project_id)
        found = services_now(workspace_id, project_id) or {"services": [], "backups": []}
        return OpenProjectState(
            id=project.id, name=project.name, link=link(), app=app_view(app_now(workspace_id, project_id)),
            beside=[OpenPart(name=item["name"], running=item["running"]) for item in found["services"]],
            last_backup=found["backups"][0]["at"] if found["backups"] else None)

    @router.get(f"{BASE}/projects/{{project_id}}/changes", tags=["open"])
    def open_changes(project_id: str, key: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]) -> list[OpenChange]:
        """Newest first, at most 50."""
        workspace_id = enter(db, key)
        project_in_workspace(db, workspace_id, project_id)
        words = {"PROPOSED": "waiting", "EXECUTED": "open", "DISMISSED": "closed", "EXPIRED": "closed"}
        return [OpenChange(title=item["title"], state="merged" if item["merged"] else words.get(item["status"], "opening"),
                           pull_request=item["url"], link=link(item["conversation_id"])) for item in changes_of(db, workspace_id, project_id)]

    @router.post(f"{BASE}/projects/{{project_id}}/changes", tags=["open"])
    def open_change(project_id: str, body: Question, key: Annotated[Any, Depends(auth)],
                          db: Annotated[Any, Depends(get_db)]) -> OpenRequest:
        """Ask for a change of the code. MercurivOps plans it and waits. Only its owner can approve, in MercurivOps."""
        workspace_id = enter(db, key, owner=True)
        project_in_workspace(db, workspace_id, project_id)
        return ask(db, key, workspace_id, body.text, project_id=project_id, new_conversation=True, mode="plan", task_type="coding")

    @router.post(f"{BASE}/projects/{{project_id}}/chats", tags=["open"])
    def open_question(project_id: str, body: Question, key: Annotated[Any, Depends(auth)],
                            db: Annotated[Any, Depends(get_db)]) -> OpenAnswer:
        """Ask a question about a project in a new chat."""
        workspace_id = enter(db, key)
        project_in_workspace(db, workspace_id, project_id)
        return ask(db, key, workspace_id, body.text, project_id=project_id, new_conversation=True, mode="ask")

    @router.get(f"{BASE}/chats/{{chat_id}}", tags=["open"])
    def open_chat(chat_id: str, key: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]) -> OpenChat:
        workspace_id = enter(db, key)
        row = own_chat(db, key, workspace_id, chat_id)
        return OpenChat(id=row.id, project_id=row.project_id, title=row.title, link=link(row.id), messages=[
            OpenMessage(role=item.role, text=item.text) for item in messages_of(db, key, workspace_id, row)])

    @router.post(f"{BASE}/chats/{{chat_id}}", tags=["open"])
    def open_follow_up(chat_id: str, body: Question, key: Annotated[Any, Depends(auth)],
                             db: Annotated[Any, Depends(get_db)]) -> OpenAnswer:
        """Go on with a chat that this key started."""
        workspace_id = enter(db, key)
        own_chat(db, key, workspace_id, chat_id)
        return ask(db, key, workspace_id, body.text, conversation_id=chat_id, mode="ask")
