"""A chatbot from one sentence: fixed files prepared as a normal change, then one real question to prove it answers.

MercurivOps fills in the name and the purpose. The model writes none of these files, and nothing is written to GitHub
until the owner opens the pull request.
"""
import base64
import html
import io
import json
import logging
import re
import secrets
import uuid
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from sqlalchemy import select

from foundation.execution.local_app import AppRunError
from foundation.store import AuditEvent, ChatGoalRecord, ChatMessage, Conversation, GitHubProposalRecord, Project
from foundation.v3.github_engineering import GitHubChangeProposal, prepare_github_change_proposal

TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / "langgraph-app"
KEYS = ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL")
FILES = (".dockerignore", ".github/workflows/chatbot-tests.yml", "Dockerfile", "app.py", "documents/README.md", "facts.md",
         "instructions.md", "page.html", "questions.json", "requirements-dev.txt", "requirements.txt", "test_app.py")
OWNERS = ("documents/README.md", "facts.md", "instructions.md", "questions.json")  # never replaced by an update
ANSWER_SECONDS = 150.0
MAX_QUESTIONS = 10
MAX_UPLOAD, MAX_TEXT, MAX_PAGES = 5_000_000, 400_000, 300
logger = logging.getLogger(__name__)


class ChatbotRequest(BaseModel):
    conversation_id: str = Field(default="", max_length=64)
    text: str = Field(min_length=1, max_length=400)
    name: str = Field(min_length=1, max_length=60)
    purpose: str = Field(min_length=1, max_length=1500)


class ChatbotQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


class ChatbotDocument(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    data: str = Field(min_length=1, max_length=MAX_UPLOAD * 4 // 3 + 4)  # base64


class ChatbotTest(BaseModel):
    ask: str = Field(min_length=1, max_length=1000)
    must: list[str] = Field(default_factory=list, max_length=10)
    must_not: list[str] = Field(default_factory=list, max_length=10)


class ChatbotChange(BaseModel):
    documents: list[ChatbotDocument] = Field(default_factory=list, max_length=10)
    questions: list[ChatbotTest] | None = Field(default=None, max_length=MAX_QUESTIONS)
    program: bool = False
    overwrite: bool = False  # also the program files the owner changed


def document_text(document: ChatbotDocument) -> tuple[str, str]:
    """Where a document goes in the repository, and its text. A PDF is turned into text here, so the chatbot needs no reader."""
    name = PurePosixPath(document.name.replace("\\", "/"))
    try:
        data = base64.b64decode(document.data, validate=True)
    except ValueError:
        raise ValueError(f"{name.name} could not be read.") from None
    if name.suffix.lower() == ".pdf":
        try:
            pages = PdfReader(io.BytesIO(data)).pages
            if len(pages) > MAX_PAGES:
                raise ValueError(f"{name.name} has more than {MAX_PAGES} pages. Split it first.")
            text = "\n\n".join(page.extract_text() for page in pages)
        except (PyPdfError, KeyError, TypeError, AttributeError, RecursionError):
            raise ValueError(f"{name.name} could not be read. It may be damaged or have a password.") from None
        if not text.strip():
            raise ValueError(f"{name.name} has only pictures, no text that can be searched.")
    elif name.suffix.lower() in (".txt", ".md"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise ValueError(f"{name.name} is not plain text. Save it as UTF-8 text or as PDF.") from None
    else:
        raise ValueError(f"{name.name} cannot be used. Choose .txt, .md or .pdf files.")
    text = "\n".join(line.rstrip() for line in text.replace("\x00", "").splitlines()).strip()
    if not text:
        raise ValueError(f"{name.name} is empty.")
    stem = re.sub(r"[^a-z0-9]+", "-", name.stem.lower()).strip("-")[:60] or "document"
    return f"documents/{stem}.txt", text + "\n"


def saved_questions(files: dict[str, bytes]) -> list[ChatbotTest]:
    """The test questions of a chatbot; none for any other app."""
    if "questions.json" not in files or "instructions.md" not in files:
        return []
    try:
        return [ChatbotTest.model_validate(item) for item in json.loads(files["questions.json"])][:MAX_QUESTIONS]
    except (ValueError, TypeError, ValidationError):
        raise AppRunError("questions.json could not be read. Each question needs \"ask\" and \"must\" or \"must_not\".") from None


def ask_questions(url: str, questions: list[ChatbotTest]) -> tuple[str, int]:
    """What is wrong with the answers, and how many were right. An answer is never repeated: it can hold private facts."""
    right = 0
    for item in questions:
        try:
            reply = httpx.post(url.rstrip("/") + "/chat", json={"message": item.ask, "thread": str(uuid.uuid4())},
                               timeout=ANSWER_SECONDS, follow_redirects=False, trust_env=False)
            said = reply.json()
            text = str(said.get("answer") or "").lower() if isinstance(said, dict) else ""
        except (httpx.HTTPError, ValueError):
            return f'It did not answer "{item.ask[:120]}".', right
        if reply.status_code in (429, 503):  # no key yet, or the daily limit: that says nothing about this version
            return "", right
        if reply.status_code != 200 or not text:
            return f'It did not answer "{item.ask[:120]}".', right
        missing = [word for word in item.must if word.lower() not in text]
        wrong = [word for word in item.must_not if word.lower() in text]
        if missing or wrong:
            return (f'Its answer to "{item.ask[:120]}" ' + " and ".join(
                [f'does not say "{word[:60]}"' for word in missing] + [f'says "{word[:60]}"' for word in wrong]) + ".")[:600], right
        right += 1
    return "", right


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
                           app_status: Callable[[str, str], dict[str, Any]], now: Callable[[], int],
                           session_factory: Callable, tracking: Callable[[], Any]) -> Callable[[], None]:
    """Returns the job that takes each chatbot's new numbers to MLflow."""
    base = "/workspaces/{workspace_id}/projects/{project_id}/chatbot"

    def earlier(db, workspace_id: str, project_id: str) -> list[GitHubChangeProposal]:
        """The chatbot changes that reached GitHub from here, newest first."""
        rows = db.scalars(select(GitHubProposalRecord).where(
            GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
            GitHubProposalRecord.status == "EXECUTED", GitHubProposalRecord.proposal_json.contains('"plan_id":"chatbot-'),
        ).order_by(GitHubProposalRecord.created_at.desc()))
        return [GitHubChangeProposal.model_validate_json(row.proposal_json) for row in rows]

    def save(db, session, actor: str, workspace_id: str, project_id: str, conversation: Conversation, new: bool,
             engine: Any, installation: int, repo_id: int, repo: dict[str, Any], files: dict[str, str], plan: str,
             title: str, summary: str, asked: str, said: str) -> tuple[GitHubChangeProposal, int]:
        """The files as one change to approve, with the two chat messages that explain it. Not committed yet."""
        head = str(repo["head_commit"])
        check = getattr(engine.provider, "workflow_permission_problem", None)
        if check and (problem := check(files)):
            raise HTTPException(409, problem)
        try:
            prop = prepare_github_change_proposal(
                workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
                repository_name=repo["full_name"], installation_id=installation, base_branch=repo["default_branch"],
                base_commit=head, proposed_files=files, provider=engine.provider,
                target_branch=f"mercurivops/chatbot-{head[:8]}-{secrets.token_hex(3)}")
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(409, str(error)[:300]) from None
        if plan == "chatbot" and (taken := [item.path for item in prop.files if item.action == "modify"]):
            raise HTTPException(409, f"This repository already has {', '.join(taken)}. A new chatbot needs a new repository "
                                     "with only a README. To change the one you have, say what to change in chat.")
        prop = prop.model_copy(update={"plan_id": f"{plan}-{head[:12]}", "conversation_id": conversation.id,
                                       "title": title, "summary": summary})
        for row in db.scalars(select(GitHubProposalRecord).where(
                GitHubProposalRecord.workspace_id == workspace_id, GitHubProposalRecord.project_id == project_id,
                GitHubProposalRecord.status == "PROPOSED")):
            if '"plan_id":"chatbot-' in row.proposal_json:
                row.status = "SUPERSEDED"
        at = now()
        if new:
            db.add(conversation)
            db.flush()
        common = {"workspace_id": workspace_id, "user_id": session.user_id, "project_id": project_id,
                  "repository_id": conversation.repository_id, "conversation_id": conversation.id}
        db.add(ChatMessage(**common, role="user", text=asked))
        db.flush()
        db.add(ChatMessage(**common, role="assistant", text=said))
        db.add(GitHubProposalRecord(
            id=prop.proposal_id, workspace_id=workspace_id, project_id=project_id, repository_id=repo_id,
            installation_id=installation, base_commit=head, target_branch=prop.target_branch,
            proposal_digest=prop.proposal_digest, status="PROPOSED", proposal_json=prop.model_dump_json(),
            created_at=at))
        record_audit(db, workspace_id, actor, "github.proposal.create", prop.proposal_id, "allowed",
                     "chatbot", conversation_id=conversation.id)
        return prop, at

    def chat_for(session, workspace_id: str, project_id: str, title: str) -> Conversation:
        return Conversation(id=uuid.uuid4().hex, workspace_id=workspace_id, user_id=session.user_id, repository_id=None,
                            project_id=project_id, title=" ".join(title.split())[:100], updated_at=now())

    def shown(conversation: Conversation, project_id: str, at: int) -> dict[str, Any]:
        return {"id": conversation.id, "title": conversation.title, "repository_id": conversation.repository_id,
                "project_id": project_id, "updated_at": at}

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
            conversation = chat_for(session, workspace_id, project_id, body.text)
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        engine, installation, repo_id = engine_for(db, session, workspace_id, project_id)
        try:
            repo = engine.provider.get_repo(installation, repo_id)
            files = chatbot_files(body.name, body.purpose, repo["default_branch"])
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(409, str(error)[:300]) from None
        prop, at = save(
            db, session, actor, workspace_id, project_id, conversation, not body.conversation_id, engine, installation,
            repo_id, repo, files, "chatbot", f"Add the chatbot {' '.join(body.name.split())}",
            "A LangGraph chatbot with a small web page, its tests and a GitHub check. It remembers each chat. "
            "Its keys are not in these files: you type them in Settings and keys.", body.text.strip(),
            "The chatbot's files are ready. Follow the steps below: "
            "check them, open the pull request, type your keys, merge and run it.")
        db.merge(ChatGoalRecord(conversation_id=conversation.id, workspace_id=workspace_id, project_id=project_id,
                                text=body.text.strip(), trained=None, updated_at=at))
        db.commit()
        return {"proposal_id": prop.proposal_id, "asked_at": at, "conversation": shown(conversation, project_id, at)}

    def read_bot(db, session, workspace_id: str, project_id: str):
        """The chatbot as it is on GitHub now, and what is different from the newest program."""
        engine, installation, repo_id = engine_for(db, session, workspace_id, project_id)
        before = earlier(db, workspace_id, project_id)
        db.rollback()  # no transaction is held while GitHub is read
        try:
            repo = engine.provider.get_repo(installation, repo_id)
            files = {path: content.decode("utf-8", errors="replace").replace("\r\n", "\n") for path, content in
                     engine.provider.read_source_tree(installation, repo_id, str(repo["head_commit"])).items()}
            if not {"app.py", "facts.md", "instructions.md"} <= set(files):
                raise ValueError("This project is not a chatbot made here.")
            name = re.match(r"Your name is (.{1,60})\.\n", files["instructions.md"])
            newest = chatbot_files(name[1] if name else "Assistant", "", repo["default_branch"])
        except (PermissionError, RuntimeError, TimeoutError, ValueError, httpx.HTTPError) as error:
            raise HTTPException(409, str(error)[:300]) from None
        program = {path: text for path, text in newest.items() if path not in OWNERS and files.get(path) != text}
        ours = {(item.path, item.content) for change in before for item in change.files}
        own = sorted(path for path in program if path in files and (path, files[path]) not in ours)
        return engine, installation, repo_id, repo, files, newest, program, own

    @router.get(base + "/change")
    def change_view(workspace_id: str, project_id: str,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        *_, repo, files, _newest, program, own = read_bot(db, session, workspace_id, project_id)
        try:
            questions = saved_questions({path: text.encode() for path, text in files.items()})
        except AppRunError:
            questions = []
        return {"documents": sorted(PurePosixPath(path).stem for path in files if re.fullmatch(r"documents/[^/]+\.txt", path)),
                "questions": [item.model_dump() for item in questions], "public": repo.get("private") is False,
                "old_program": bool(program), "changed_by_you": own}

    @router.post(base + "/change")
    def change(workspace_id: str, project_id: str, body: ChatbotChange,
               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Documents, test questions and the newest program for a chatbot that exists, as one normal pull request."""
        actor = authorize_owner(db, session, workspace_id, project_id)
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        if any(not item.must and not item.must_not for item in body.questions or []):
            raise HTTPException(409, "Each test question needs a word that must, or must not, be in the answer.")
        try:
            if sum(len(item.data) for item in body.documents) > MAX_UPLOAD * 4 // 3 + 40:
                raise ValueError("Together the documents can be at most 5 MB.")
            documents = dict(map(document_text, body.documents))
            if len(documents) < len(body.documents):
                raise ValueError("Two documents have the same name.")
            if sum(map(len, documents.values())) > MAX_TEXT:
                raise ValueError("Together the documents have too much text. Add them in smaller groups.")
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        engine, installation, repo_id, repo, files, newest, program, own = read_bot(db, session, workspace_id, project_id)
        wanted = dict(documents)
        if body.questions is not None:
            wanted["questions.json"] = json.dumps(
                [item.model_dump() for item in body.questions], indent=2, ensure_ascii=False) + "\n"
        # An older chatbot cannot search documents or keep numbers, so it gets the new program with them.
        if program and (body.program or (documents and "documents/README.md" not in files)):
            if own and not body.overwrite:
                raise HTTPException(409, f"You changed {', '.join(own)} yourself. The update replaces your version. "
                                         "Tick the box if that is fine.")
            wanted = {**program, **{path: newest[path] for path in OWNERS if path not in files}, **wanted}
        wanted = {path: text for path, text in wanted.items() if files.get(path) != text}
        if not wanted:
            raise HTTPException(409, "Nothing would change.")
        parts = [f"{len(documents)} document{'s' if len(documents) != 1 else ''}"] if documents else []
        parts += ["test questions"] if "questions.json" in wanted and body.questions is not None else []
        parts += ["the newest program"] if set(wanted) & set(program) else []
        what = " and ".join(filter(None, (", ".join(parts[:-1]), parts[-1])))
        conversation = chat_for(session, workspace_id, project_id, f"Update the chatbot: {what}")
        _prop, at = save(
            db, session, actor, workspace_id, project_id, conversation, True, engine, installation, repo_id, repo, wanted,
            "chatbot-change", f"Update the chatbot: {what}",
            "Your facts.md and instructions.md stay as they are. Nothing changes for people until you merge and run it.",
            f"Update my chatbot: {what}", "The change is ready. Check the files, open the pull request, merge it, "
            "then run the new version. If it has test questions, I ask them before the new version stays.")
        db.commit()
        return {"conversation": shown(conversation, project_id, at)}

    @router.get(base)
    def status(workspace_id: str, project_id: str,
               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Whether the version running now has answered a real question."""
        authorize_owner(db, session, workspace_id, project_id)
        commit = app_status(workspace_id, project_id)["commit"]
        return {"commit": commit, "answered": answered(db, workspace_id, project_id, commit),
                "chatbot": bool(earlier(db, workspace_id, project_id))}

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

    def collect() -> None:
        """Speed, tokens and errors of each chatbot's new answers. The chatbots hand out no text here."""
        with session_factory() as db:
            found = db.execute(select(Project.workspace_id, Project.id, Project.name).where(Project.id.in_(
                select(GitHubProposalRecord.project_id).where(
                    GitHubProposalRecord.status == "EXECUTED",
                    GitHubProposalRecord.proposal_json.contains('"plan_id":"chatbot-'))))).all()
        for workspace_id, project_id, name in found:
            state = app_status(workspace_id, project_id)
            if state["state"] == "HEALTHY" and state["url"]:
                try:
                    tracking().record_answers(name, project_id, state["commit"], state["url"])
                except AppRunError as error:
                    logger.info("chatbot_numbers.skipped %s", error)

    return collect
