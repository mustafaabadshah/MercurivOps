"""A chatbot from one sentence: fixed files prepared as a normal change, then one real question to prove it answers.

MercurivOps fills in the name and the purpose. The model writes none of these files, and nothing is written to GitHub
until the owner opens the pull request.
"""
import html
import re
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from foundation.store import AuditEvent, ChatGoalRecord, ChatMessage, Conversation, GitHubProposalRecord
from foundation.v3.github_engineering import prepare_github_change_proposal

TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / "langgraph-app"
KEYS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")
FILES = (".dockerignore", ".github/workflows/chatbot-tests.yml", "Dockerfile", "app.py", "facts.md", "instructions.md",
         "page.html", "requirements-dev.txt", "requirements.txt", "test_app.py")
ANSWER_SECONDS = 150.0


class ChatbotRequest(BaseModel):
    conversation_id: str = Field(default="", max_length=64)
    text: str = Field(min_length=1, max_length=400)
    name: str = Field(min_length=1, max_length=60)
    purpose: str = Field(min_length=1, max_length=1500)


class ChatbotQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


def chatbot_files(name: str, purpose: str, branch: str) -> dict[str, str]:
    if not re.fullmatch(r"[\w./-]+", branch):
        raise ValueError("The branch name has characters that cannot be used in a workflow.")
    name = " ".join(name.split())
    filled = {"{{BRANCH}}": branch, "{{NAME}}": name, "{{PURPOSE}}": purpose.strip()}
    files = {}
    for path in FILES:
        text = (TEMPLATE / path).read_text(encoding="utf-8")
        values = {**filled, "{{NAME}}": html.escape(name)} if path.endswith(".html") else filled
        # One pass, so what the owner typed is never treated as a place to fill in.
        files[path] = re.sub("|".join(map(re.escape, values)), lambda found, values=values: values[found[0]], text)
    return files


def install_chatbot_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                           engine_for: Callable, conversation_of: Callable, stopped: Callable, record_audit: Callable,
                           app_status: Callable[[str, str], dict[str, Any]], now: Callable[[], int]) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/chatbot"

    def answered(db, workspace_id: str, project_id: str, commit: str) -> bool:
        return bool(commit) and db.scalar(select(AuditEvent.id).where(
            AuditEvent.workspace_id == workspace_id, AuditEvent.action == "app.chatbot.answered",
            AuditEvent.target == f"{project_id}@{commit}").limit(1)) is not None

    @router.post(base + "/proposal")
    def prepare(workspace_id: str, project_id: str, body: ChatbotRequest,
                session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = authorize_owner(db, session, workspace_id, project_id)
        if body.conversation_id:
            conversation = conversation_of(db, session, workspace_id, body.conversation_id)
            if conversation.project_id != project_id:
                raise HTTPException(409, "This chat belongs to another project.")
        else:  # the first sentence of a new chat; it is kept only when the files are ready
            conversation = Conversation(
                id=uuid.uuid4().hex, workspace_id=workspace_id, user_id=session.user_id, repository_id=None,
                project_id=project_id, title=" ".join(body.text.split())[:100], updated_at=now())
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        engine, installation, repo_id = engine_for(db, session, workspace_id, project_id)
        try:
            repo = engine.provider.get_repo(installation, repo_id)
            head, branch = str(repo["head_commit"]), repo["default_branch"]
            files = chatbot_files(body.name, body.purpose, branch)
            check = getattr(engine.provider, "workflow_permission_problem", None)
            if check and (problem := check(files)):
                raise HTTPException(409, problem)
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
                repository_name=repo["full_name"], installation_id=installation, base_branch=branch,
                base_commit=head, proposed_files=files, provider=engine.provider,
                target_branch=f"mercurivops/chatbot-{head[:8]}-{secrets.token_hex(3)}")
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(409, str(error)[:300]) from None
        if taken := [item.path for item in prop.files if item.action == "modify"]:
            raise HTTPException(409, f"This repository already has {', '.join(taken)}. A new chatbot needs a new repository "
                                     "with only a README. To change the one you have, say what to change in chat.")
        prop = prop.model_copy(update={
            "plan_id": f"chatbot-{head[:12]}", "conversation_id": conversation.id,
            "title": f"Add the chatbot {' '.join(body.name.split())}",
            "summary": "A LangGraph chatbot with a small web page, its tests and a GitHub check. It remembers each chat. "
                       "Its keys are not in these files: you type them in Settings and keys."})
        for row in db.scalars(select(GitHubProposalRecord).where(
                GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
                GitHubProposalRecord.status == "PROPOSED")):
            if '"plan_id":"chatbot-' in row.proposal_json:
                row.status = "SUPERSEDED"
        at = now()
        if not body.conversation_id:
            db.add(conversation)
            db.flush()
        common = {"workspace_id": workspace_id, "user_id": session.user_id, "project_id": project_id,
                  "repository_id": conversation.repository_id, "conversation_id": conversation.id}
        db.add(ChatMessage(**common, role="user", text=body.text.strip()))
        db.flush()
        db.add(ChatMessage(**common, role="assistant", text="The chatbot's files are ready. Follow the steps below: "
                           "check them, open the pull request, type your keys, merge and run it."))
        db.merge(ChatGoalRecord(conversation_id=conversation.id, workspace_id=workspace_id, project_id=project_id,
                                text=body.text.strip(), trained=None, updated_at=at))
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
            installation_id=installation, base_commit=head, target_branch=prop.target_branch,
            proposal_digest=prop.proposal_digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_at=at))
        record_audit(db, workspace_id, actor, "github.proposal.create", prop.proposal_id, "allowed",
                     "chatbot", conversation_id=conversation.id)
        db.commit()
        return {"proposal_id": prop.proposal_id, "asked_at": at, "conversation": {
            "id": conversation.id, "title": conversation.title, "repository_id": conversation.repository_id,
            "project_id": project_id, "updated_at": at}}

    @router.get(base)
    def status(workspace_id: str, project_id: str,
               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Whether the version running now has answered a real question."""
        authorize_owner(db, session, workspace_id, project_id)
        commit = app_status(workspace_id, project_id)["commit"]
        return {"commit": commit, "answered": answered(db, workspace_id, project_id, commit)}

    @router.post(base + "/ask")
    def ask(workspace_id: str, project_id: str, body: ChatbotQuestion,
            session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """One real question to the running chatbot. Only that it answered is recorded, not what was said."""
        actor = authorize_owner(db, session, workspace_id, project_id)
        found = app_status(workspace_id, project_id)
        if found["state"] != "HEALTHY" or not found["url"]:
            raise HTTPException(409, "The chatbot is not running yet.")
        db.rollback()  # no transaction is held while the model thinks
        try:
            reply = httpx.post(found["url"] + "chat", json={"message": body.question, "thread": str(uuid.uuid4())},
                               timeout=ANSWER_SECONDS, follow_redirects=False, trust_env=False)
            said = reply.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(409, "The chatbot did not answer. Look at its log or try again.") from None
        said = said if isinstance(said, dict) else {}
        text = said.get("answer") if reply.status_code == 200 else None
        if not isinstance(text, str) or not text.strip():
            why = said.get("detail")
            raise HTTPException(409, why[:300] if isinstance(why, str) else "The app has no /chat page that answers.")
        record_audit(db, workspace_id, actor, "app.chatbot.answered", f"{project_id}@{found['commit']}", "allowed",
                     "answered_a_question")
        db.commit()
        return {"commit": found["commit"], "answered": True, "answer": text.strip()[:4000]}
