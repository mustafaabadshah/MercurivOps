"""One project's history in plain words, read from the audit records. Nothing is stored here."""
import re
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select

from foundation.store import AuditEvent, Conversation, GitHubProposalRecord, IacProposalRecord

# Actions a person cares about. Everything else, such as the model's tool calls, stays on the Activity page.
STEPS = {
    "plan.approve": "Plan approved",
    "plan.cancel": "Plan cancelled",
    "github.proposal.create": "File changes prepared",
    "github.proposal.approve": "File changes approved",
    "github.proposal.execute": "Pull request opened",
    "github.proposal.dismiss": "File changes dismissed",
    "github.pull.merge": "Pull request merged",
    "chat.auto_approve": "Auto-approve switched",
    "app.run.approve": "Run started",
    "app.run.go_back": "Going back to the version before",
    "app.run.stop": "App stopped",
    "app.run.result": "Result",
    "app.tests.approve": "Tests started",
    "app.tests.change": "Tests started on the prepared changes",
    "app.chatbot.answered": "The chatbot answered a real question",
    "app.setting.save": "Setting or key saved",
    "app.setting.remove": "Setting or key removed",
    "app.scan": "Security check",
    "app.terraform.plan": "Terraform plan started",
    "app.terraform.approve": "Terraform plan approved",
    "app.kubernetes.plan": "Kubernetes plan started",
    "app.kubernetes.approve": "Kubernetes deploy approved",
    "app.kubernetes.rollback": "Kubernetes go back approved",
    "app.kubernetes.remove": "Kubernetes removal approved",
    "app.watch.failed": "The app failed",
    "app.watch.resolved": "The app recovered",
    "data.train": "Model trained",
    "data.restore": "Data version restored",
}
RESULTS = {
    "HEALTHY": "The app is running and answering",
    "PLANNED": "The plan is ready",
    "NO_CHANGES": "Nothing to change",
    "REMOVED": "Removed",
    "TESTS_PASSED": "Tests passed",
    "TESTS_FAILED": "Tests failed",
    "NOT_RUN": "Tests not run",
    "UNCONFIRMED": "Not confirmed",
    "FAILED": "Failed",
}
BAD = {"FAILED", "TESTS_FAILED", "NOT_RUN", "UNCONFIRMED"}
AUTO = " (auto-approve)"


def install_project_overview_routes(router: APIRouter, *, auth: Callable, get_db: Callable,
                                    authorize_owner: Callable, repo_of: Callable) -> None:
    @router.get("/workspaces/{workspace_id}/projects/{project_id}/timeline")
    def timeline(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        repo = repo_of(db, workspace_id, project_id)
        name = repo.name if repo else ""
        proposals = set()
        for table in (GitHubProposalRecord, IacProposalRecord):
            proposals |= set(db.scalars(select(table.id).where(
                table.workspace_id == workspace_id, table.project_id == project_id)))
        chats = set(db.scalars(select(Conversation.id).where(
            Conversation.workspace_id == workspace_id, Conversation.project_id == project_id)))
        prefixes = (f"{project_id}@", *((f"{name}@",) if name else ()))
        events, merged = [], set()
        for row in db.scalars(select(AuditEvent).where(
                AuditEvent.workspace_id == workspace_id, AuditEvent.action.in_(STEPS),
        ).order_by(AuditEvent.id.desc()).limit(2000)):
            first = row.target.split(" ")[0]
            if not (first == project_id or first in proposals or row.target.startswith(prefixes)
                    or row.conversation_id in chats):
                continue
            if row.action == "github.pull.merge" and row.decision == "allowed":
                if row.target in merged:  # recorded when pressed and again when seen on GitHub: one merge
                    continue
                merged.add(row.target)
            events.append(_event(row, actor_id, name))
            if len(events) == 60:
                break
        return {"repository": name, "events": events}


def _event(row: AuditEvent, actor_id: str, repository: str) -> dict[str, Any]:
    detail = row.detail.removesuffix(AUTO)
    what, note, failed = STEPS[row.action], "", row.decision == "denied"
    who = "Auto-approve" if row.detail.endswith(AUTO) else "You" if row.actor_id == actor_id else "A teammate"
    if row.action == "app.run.result":
        state, _, reason = detail.partition(": ")
        what, note, failed, who = RESULTS.get(state, state), reason, state in BAD, "MercurivOps"
    elif row.action.startswith("app.watch."):
        who = "MercurivOps"
    elif row.action == "chat.auto_approve":
        what = f"Auto-approve turned {detail}"
    elif row.action in ("app.scan", "app.setting.save", "app.setting.remove"):
        note = detail
    elif failed:
        what, note = f"{what}: refused", detail
    number = re.match(r"pull=(\d+)", detail) if row.action == "github.pull.merge" else re.fullmatch(r"pr#(\d+)", row.target)
    commit = re.search(r"@([0-9a-f]{7})[0-9a-f]{33}\b", row.target)
    return {"id": row.id, "at": row.recorded_at, "what": what, "who": who, "failed": failed, "note": note[-300:],
            "version": commit[1] if commit else "",
            "link": f"https://github.com/{repository}/pull/{number[1]}" if number and repository else ""}
