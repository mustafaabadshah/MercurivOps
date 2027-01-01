"""One project's history in plain words, read from the audit records. Nothing is stored here."""
import json
import math
import re
import shutil
import statistics
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select

from foundation.execution.data_versions import data_root
from foundation.integrations.broker import PROJECT_FILES
from foundation.store import AuditEvent, Conversation, GitHubProposalRecord, IacProposalRecord
from foundation.v3.plan_changes import pages_in

# Which tool a recorded step used, so chat can explain what really happened in this project.
TOOLS = {
    "github.": "GitHub, through Open Connector (branch, pull request, merge)",
    "app.run.": "Docker on this computer (builds the image from the Dockerfile and runs it as a container)",
    "app.test_copy.": "Docker on this computer (a test copy beside the live app, with a copy of its data)",
    "app.tests.": "pytest in a Docker container without network (the project's own tests)",
    "app.scan": "Gitleaks and Trivy (secrets and known security holes)",
    "app.security": "Trivy, once a day on the version that runs (known security holes)",
    "app.setting.": "Settings and keys (stored encrypted, given to the app only when it starts)",
    "app.services.": "Postgres and Redis in Docker on this computer, made for this app alone",
    "app.terraform.": "Terraform",
    "app.kubernetes.": "Kubernetes with Helm, on this computer",
    "app.chatbot.": "one real question to the running chatbot",
    "app.link.": "Cloudflare Quick Tunnel (a temporary web link, open only to chosen email addresses)",
    "app.watch.": "the MercurivOps watcher (only notices when the app stops or answers again; it never starts an app)",
    "data.drift": "Evidently (compares what people send with the training data)",
    "data.": "DVC (data versions) and training in Docker",
}
_NOT_LIVE = re.compile(
    r"\b(?:have\s?n['\u2019]?o?t|has\s?n['\u2019]?o?t|not)\s+(?:been\s+)?(?:yet\s+)?deployed\b(?:\s+(?:anything|it|this|yet))?"
    r"|\bnothing (?:is|has been) (?:deployed|running)\b|\b(?:is not|isn['\u2019]t) running yet\b", re.IGNORECASE)
_STILL_WAITING = re.compile(r"\b(?:still |now )?(?:waiting|waits) (?:for|on) your (?:approval|review)\b", re.IGNORECASE)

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
    "app.test_copy.approve": "Test copy started",
    "app.test_copy.remove": "Test copy removed",
    "app.tests.approve": "Tests started",
    "app.tests.change": "Tests started on the prepared changes",
    "app.chatbot.answered": "The chatbot answered a real question",
    "app.link.approve": "A temporary web link was opened",
    "app.link.close": "The web link was closed",
    "app.chatbot.tests": "The chatbot's test questions were asked",
    "app.setting.save": "Setting or key saved",
    "app.setting.remove": "Setting or key removed",
    "app.services.create": "Database made for the app",
    "app.services.backup": "Backup of the database",
    "app.services.start": "Database and app started again",
    "app.services.restore": "Restoring a backup",
    "app.services.delete": "Database deleted",
    "app.scan": "Security check",
    "app.security": "Daily security check",
    "app.terraform.plan": "Terraform plan started",
    "app.terraform.approve": "Terraform plan approved",
    "app.kubernetes.plan": "Kubernetes plan started",
    "app.kubernetes.approve": "Kubernetes deploy approved",
    "app.kubernetes.rollback": "Kubernetes go back approved",
    "app.kubernetes.remove": "Kubernetes removal approved",
    "app.watch.failed": "The app failed",
    "app.watch.resolved": "The app recovered", "app.watch.woken": "The app was started again after Docker was off",
    "data.train": "Model trained",
    "data.drift": "New data compared with the training data",
    "data.restore": "Data version restored",
}
RESULTS = {
    "HEALTHY": "The app is running and answering",
    "PLANNED": "The plan is ready",
    "NO_CHANGES": "Nothing to change",
    "REMOVED": "Removed",
    "TEST_COPY": "The test copy is running",
    "TEST_COPY_FAILED": "The test copy did not start",
    "TESTS_PASSED": "Tests passed",
    "TESTS_FAILED": "Tests failed",
    "NOT_RUN": "Tests not run",
    "UNCONFIRMED": "Not confirmed",
    "FAILED": "Failed",
}
BAD = {"FAILED", "TEST_COPY_FAILED", "TESTS_FAILED", "NOT_RUN", "UNCONFIRMED"}
AUTO = " (auto-approve)"


LOW_SPACE = 5 * 1024 ** 3


def nearly_full() -> list[dict[str, Any]]:
    """Drives MercurivOps and its data use that have less than 5 GB left."""
    # shortcut: Docker may keep its data on another drive than these, ask Docker when someone does that.
    places = {path.anchor: path for path in (Path.home(), Path(__file__).resolve(), data_root().resolve())}
    free = {name.rstrip("\\/") or name: shutil.disk_usage(name).free for name in sorted(places)}
    return [{"name": name, "free_gb": round(left / 1024 ** 3, 1)} for name, left in free.items() if left < LOW_SPACE]


def space_note() -> str:
    """For questions about a full disk: the model once advised to delete backups of a few KB."""
    places = {path.anchor for path in (Path.home(), Path(__file__).resolve(), data_root().resolve())}
    free = ", ".join(f"{name.rstrip(chr(92) + '/') or name} {shutil.disk_usage(name).free / 1024 ** 3:.0f} GB free" for name in sorted(places))
    return (f"[Disk space of this computer (checked just now)]\n{free}. MercurivOps removes its own old app images by itself: only the running version and "
            "the one before stay. Never advise deleting backups or the app's volumes to win space, they are small. What is usually large: the Recycle "
            "Bin, Downloads, unused programs, and Docker images of other work, which only the user can judge. You cannot see what fills the disk.")


def week_note(db, workspace_id: str, project_id: str, name: str) -> str:
    """One project's last seven days in a line, to compare projects."""
    found = delivery_numbers(_rows(db, workspace_id, project_id, name, 2000), 7)
    return (f"last 7 days: {found['live']} versions put live, failed starts: {found['failed']}, stopped or failed {found['stops']} times"
            + (f", {_long(found['down_seconds'])} down" if found["stops"] else "") + (", down now" if found["down_now"] else ""))


def projects_note(found: list[tuple[str, dict[str, Any] | None, str]]) -> str:
    """For a chat without a project: what runs in each one, so the answer is not 'I cannot see that'."""
    if not found:
        return ""
    words = {"HEALTHY": "running", "ROLLED_BACK": "running, the version before", "UNHEALTHY": "started but not answering", "STOPPED": "stopped by itself",
             "NOT_RUNNING": "not running", "BUILDING": "starting", "FAILED": "did not start"}
    lines = [f"- {name}: " + ("not known, Docker did not answer" if state is None else words.get(state["state"], "not known")
                              + (f" at {state['url']}, version {state['commit'][:7]}" if state.get("url") else "")
                              + (f". Open problem: {state['incident']['reason']}" if state.get("incident") else "")) + f"; {week}" for name, state, week in found]
    return ("[The user's projects and what runs on this computer (authoritative, checked just now)]\n" + "\n".join(lines)
            + "\nThese projects are connected. No project is chosen in this chat: to work on one, the user presses 'Choose a project' in the message box.")


def install_project_overview_routes(router: APIRouter, *, auth: Callable, get_db: Callable, membership: Callable,
                                    authorize_owner: Callable, repo_of: Callable, hosted: bool) -> None:
    @router.get("/workspaces/{workspace_id}/low-space")
    def low_space(workspace_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        membership(db, session, workspace_id)
        return {"drives": [] if hosted else nearly_full()}

    @router.get("/workspaces/{workspace_id}/projects/{project_id}/timeline")
    def timeline(workspace_id: str, project_id: str,
                 session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        repo = repo_of(db, workspace_id, project_id)
        name = repo.name if repo else ""
        rows = _rows(db, workspace_id, project_id, name, 2000)
        return {"repository": name, "events": [_event(row, actor_id, name) for row in rows[:60]],
                "numbers": delivery_numbers(rows, 7)}


def _rows(db, workspace_id: str, project_id: str, name: str, most: int = 60) -> list[AuditEvent]:
    """This project's last recorded steps, newest first."""
    proposals = set()
    for table in (GitHubProposalRecord, IacProposalRecord):
        proposals |= set(db.scalars(select(table.id).where(
            table.workspace_id == workspace_id, table.project_id == project_id)))
    chats = set(db.scalars(select(Conversation.id).where(
        Conversation.workspace_id == workspace_id, Conversation.project_id == project_id)))
    prefixes = (f"{project_id}@", *((f"{name}@",) if name else ()))
    rows, merged = [], set()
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
        rows.append(row)
        if len(rows) == most:
            break
    return rows


def delivery_numbers(rows: list[AuditEvent], days: float, now: float | None = None) -> dict[str, Any]:
    """How often versions went live, how many starts failed and how long the app was down. ``rows`` come newest first."""
    now = now or time.time()
    since = now - days * 86400
    started: dict[str, bool] = {}
    prepared: dict[str, int] = {}
    waiting: list[int] = []  # when the changes that are merged but not live yet were prepared
    live = failed = stops = down = 0
    to_live, broken = [], None
    for row in reversed(rows):
        if row.action == "app.run.approve":
            started[row.target] = True
        elif row.action == "app.run.result" and started.pop(row.target, False):
            good = row.detail == "HEALTHY"
            if row.recorded_at >= since:
                live, failed = live + good, failed + (not good)
                if good:
                    to_live += [row.recorded_at - at for at in waiting]
            if good:
                waiting = []
        elif row.action == "github.proposal.create":
            prepared[row.target] = row.recorded_at
        elif row.action == "github.pull.merge" and row.decision == "allowed" and row.target in prepared:
            waiting.append(prepared.pop(row.target))
        elif row.action == "app.watch.failed" and broken is None:
            broken = row.recorded_at
        elif row.action == "app.watch.resolved" and broken is not None:
            if row.recorded_at >= since:
                stops, down = stops + 1, down + row.recorded_at - max(broken, since)
            broken = None
    if broken is not None:
        stops, down = stops + 1, down + now - max(broken, since)
    return {"days": days, "live": live, "failed": failed, "stops": stops, "down_seconds": int(down), "down_now": broken is not None,
            "to_live_seconds": int(statistics.median(to_live)) if to_live else None}


def _long(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute"
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{minutes / 60:.1f} hours" if minutes < 2880 else f"{minutes / 1440:.1f} days"


def numbers_note(rows: list[AuditEvent]) -> str:
    """Counted here, because the model saw only the last steps and called the last stop the only one."""
    said = []
    for days, name in ((1, "Last 24 hours"), (7, "Last 7 days"), (30, "Last 30 days")):
        found = delivery_numbers(rows, days)
        said.append(f"- {name}: {found['live']} versions put live, failed starts: {found['failed']}; the app stopped or failed {found['stops']} times"
                    + (f", {_long(found['down_seconds'])} down in total" if found["stops"] else "") + (", and is down now" if found["down_now"] else "")
                    + (f"; half of the changes went from prepared to live within {_long(found['to_live_seconds'])}" if found["to_live_seconds"] is not None else ""))
    return ("Counted from all records (use these for how often, how many, how long and down time):\n" + "\n".join(said)
            + "\n- MercurivOps sees a stop only while it runs itself, so there is no exact uptime percentage. A stop that the owner chose is not counted.")


def _per_day(items: list[tuple[str, int]]) -> str:
    """Counted here, because the model counts long lists wrong."""
    days: dict[str, list[str]] = {}
    for day, number in items:
        days.setdefault(day, []).append(str(number))
    return "; ".join(f"{day}: {len(numbers)} ({', '.join(numbers)})" for day, numbers in days.items())


def _time(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).strftime("%d %b %H:%M")


# A name in quotes that starts with a capital letter is a button or a page, and one in small letters is typed in the chat.
# tests/test_project_overview.py checks that the page has each of them.
GUIDE = """[What the user can do in MercurivOps, and where. These work today; name the button instead of offering to write code for it]
- In chat: 'deploy this app' runs it, 'stop my app' stops it, 'merge it' opens the merge popup, 'run it with Terraform', 'run it on Kubernetes', 'show my data'.
- The app's box in chat ('Your app'): 'Go back' (one version only, the one before; saved chats and files in /data stay, because /data is a Docker volume outside the container), 'Settings and keys' (stored encrypted, given to the app when it starts, never typed in chat; whoever controls Docker on this computer can read them there), 'Check for security problems', 'Stop'.
- 'Share with teammates', in the same box: a temporary web link. The user types the email addresses and sends the link to those people; MercurivOps does not send it. Each opens it and signs in with a code that comes by email. It works while this computer is on and ends after the chosen hours, when the user closes it, or when the app is updated or restarted; then they share again and the address is new. It is for testing with trusted people, not for customers.
- Chatbots: 'Documents and tests' in the same box adds text or PDF files and test questions as a pull request. The chatbot knows them only after the user merges it and the new version runs. It does not change facts.md or instructions.md: for those the user asks for the change here in chat. A new version that fails its test questions is replaced by the version before. The chatbot's own AI model, address and key are in 'Settings and keys' in its box, not on the 'Settings' page.
- Data: 'show my data' opens the data card: replace the file, train again, go back to an older data version, compare new data with the training data.
- Databases: an app that runs with the Run button can have its own Postgres, its own Redis and a background worker, free, in Docker on this computer. The user asks here for the change ("save the chats in Postgres"), merges it and presses 'Create and run'. Nobody types a password or starts a container by hand. 'show my database' opens its box: 'Back up now', 'Restore', 'Delete'. Postgres is backed up once a day while MercurivOps runs and before each new version, and the newest 7 backups are kept; Redis has no backups. Not yet for an app that runs with Terraform, on Kubernetes or on an online server. MySQL and MongoDB: not yet.
- Logs: 'show me the logs' opens what the app, its worker or its database printed, with a search and a button that puts lines in the message box. You cannot read the logs yourself.
- Security: MercurivOps checks the running version for known holes once a day and tells the user on Slack. 'Status' shows the result with 'Check now', 'Run again' (takes the newest base image) and 'Ask for the fix'. Nobody has to set this up.
- Test copy: 'Try it first' beside 'Merge pull request' (or 'try it first' in chat) runs an open pull request that MercurivOps made, before it is merged, beside the live app and at another address. It gets its own Postgres with a copy of the live data (from the newest backup, at most about a day old), a copy of the files in /data, an empty Redis, its worker and the same saved keys, so its AI questions cost the same. Nothing done in it reaches the live data. One at a time; it is removed after the merge, with 'Remove', or after 4 hours. It never alerts. Not possible: a permanent staging app, a test copy on a server or Kubernetes, sharing one with teammates, or one for an app whose database address the user typed.
- What protects the running app: tests before the pull request, GitHub checks, the health check and test questions at the start with an automatic return to the version before, and 'Go back'.
- 'Automations' page: what MercurivOps does by itself, when it last did it, and the problems it found.
- 'Connectors' page: start and stop Grafana with Prometheus (charts) and MLflow (model records), and connect GitHub and Slack.
- 'Status' page: all projects with what runs, and for one project its numbers of the last 7 days (versions, down time), security, logs, tools and what happened. 'Settings': the AI model and its key, for MercurivOps itself and this chat.
- 'Auto-approve' in a chat approves plans and changes for the user, runs the tests, opens the pull request and, after the user merges, runs the new version. It never merges, and leaves workflow files to the user. It runs code the user has not read. It works on the server, so the page can be closed, also after a restart of MercurivOps. Slack, when it is on, tells when a pull request is ready to merge or why it stopped. It ends when the user signs out or after a day. Home and Status list these jobs. 'Start with Windows' in Settings starts MercurivOps and Docker at the Windows sign-in; it is off until the owner turns it on.
- What leaves this computer: the question, this chat and the project files needed for the answer go to the AI provider chosen in Settings. MercurivOps does not send it the rows of the training data or saved keys.
- A stopped or crashed app does not start again by itself, also not after a restart of this computer. MercurivOps tells the user in chat and in Slack, and the user starts it. Only on Kubernetes does the cluster restart a crashed app.
- AWS, Azure or Google Cloud: never used with a real account yet. When asked for it, say that first, then name what works here for free.
- When the user asks which tools work: proven here with real projects are GitHub (read, pull requests, merge), Docker, Trivy, Gitleaks, Terraform on this computer, Helm with a small Kubernetes, DVC, MLflow, Prometheus with Grafana, Postgres, Redis and Slack alerts. Jenkins, GitLab, Azure DevOps, Ansible, Mage and an own Kubernetes cluster have code but were never connected to a real account: say that, and never call them available. A tool in your own list is not proof that it works."""

TOOL_LABELS = {"Charts (Prometheus and Grafana)": ("Grafana", "Prometheus"), "Model records (MLflow)": ("MLflow",)}


def services_note(beside: dict[str, Any] | None) -> str:
    """The app's Postgres, Redis and worker, for the chat. ``beside`` is what the owner's screen shows, or None when Docker did not say."""
    if beside is None:
        return ""
    if not beside["services"]:
        return ("[This app's database (authoritative)]\nThe app has no Postgres, no Redis and no background worker made by MercurivOps."
                + (f" Backups of an earlier Postgres are kept in {beside['folder']}." if beside["backups"] else ""))
    parts = [f"{item['name']}: {'running' if item['running'] else 'stopped'}"
             + (f", uses {item['memory'] / 1024 ** 2:.0f} MB of memory" if item["running"] and item["memory"] else "") for item in beside["services"]]
    saved = beside["backups"]
    backups = "" if all(item["id"] != "db" for item in beside["services"]) else (
        f" Newest backup of Postgres: {_time(saved[0]['at'])}. {len(saved)} kept in {beside['folder']}, on this computer, {sum(item['size'] for item in saved) / 1024 ** 2:.1f} MB together." if saved else " Postgres has no backup yet.")
    return ("[This app's database (authoritative, checked just now)]\n" + "; ".join(parts) + "." + backups
            + " Only this app can reach them. You cannot read what is in them, and the password is never shown. Nobody can look it up or change it, "
              "also not under 'Settings and keys'." + (" A backup is an ordinary file, not encrypted: whoever can open that folder can copy it." if saved else ""))


def running_app_note(found: dict[str, Any] | None, tools: dict[str, dict[str, Any]]) -> str:
    """What this project's app and the helper tools are doing right now, so chat never guesses. ``tools`` is keyed by TOOL_LABELS."""
    words = {"RUNNING": "running", "NOT_RUNNING": "stopped. The user starts it in Connectors", "STARTING": "still starting"}
    helpers = "".join(f" {label}: {words.get(tool.get('state', ''), 'not answering')}{' at ' + tool['link'] if tool.get('link') else ''}."
                      for label, tool in tools.items()) + (" Checked just now." if tools else "")
    if not found:
        return f"[Helper tools (authoritative)]\n{helpers.strip()}" if helpers else ""
    head = "[This project's app on this computer (authoritative, checked just now)]\n"
    rules = (" If it stops or crashes it does not start again by itself (no restart rule); the user starts it. MercurivOps reads "
             "only its Dockerfile, so never advise a change in a compose file for this app. Never give a port such as 8080 as the link. To run or stop it the user types 'deploy this app' or "
             "'stop my app'; to merge, 'merge it'. Never say you ran or merged anything. Never ask for a key or password in chat: "
             "the user types it under 'Settings and keys' in the app's box.")
    if not found.get("url"):
        return f"{head}State: {found['state']}. It has no link right now.{rules}{helpers}"
    how = ("Terraform, so a new version also goes live with Terraform: type run it with Terraform" if found.get("terraform")
           else "Docker by the Run button")
    return (f"{head}It is running version {found['commit'][:7]} at {found['url']} (state {found['state']}), started with {how}. "
            + (f"It uses {found['memory'] / 1024 ** 2:.0f} MB of memory. " if found.get("memory") else "")
            + (("'Go back' returns to the same code on the base system from before. " if found["back_to"] == found["commit"] else
                f"'Go back' returns to version {found['back_to'][:7]}. ") if found.get("can_go_back") and found.get("back_to") else "")
            + "That link opens only on this computer; 'Share with teammates' makes one for someone elsewhere. "
            "If the app itself uses an AI key, such as a chatbot, those people use the user's key: only for trusted people, not customers."
            f"{rules}{helpers}")


def project_facts(db, workspace_id: str, project_id: str, name: str, actor_id: str, running: str,
                  changes: list[dict[str, Any]], files: list[str] | None = None, on_github: list[dict[str, Any]] | None = None,
                  newest: str = "", data: str = "") -> str:
    """What happened in this project, for the chat model. Only recorded steps; ``changes`` come newest first.

    ``on_github`` is the list of open pull requests as GitHub has it now, or None when it was not read.
    """
    rows = _rows(db, workspace_id, project_id, name, 2000)  # an older merge keeps its date, an older tool its place
    tools = [text for start, text in TOOLS.items() if any(row.action.startswith(start) for row in rows)]
    live = next((at for at, item in enumerate(changes) if item["merge_sha"] and running.startswith(item["merge_sha"])), None)  # the records keep 12 characters
    merges = {row.target: _event(row, actor_id, name) for row in rows
              if row.action == "github.pull.merge" and row.decision == "allowed"}
    open_now = [item for item in changes if item["status"] == "EXECUTED" and not item["merged"]
                and (on_github is None or item["number"] in {pull["number"] for pull in on_github})]
    lines, left_out = [], 0
    for at, item in enumerate(changes):
        if at >= 8 and not item["merged"] and item not in open_now:
            left_out += 1
            continue
        if item["merged"]:
            pressed = merges.get(item.get("id"))
            said = "merged" + (f" {_time(pressed['at'])} by {pressed['who']}" if pressed else "") + ("" if live is None else ", running now: it is the newest change in the running version" if at == live else
                               ", part of the running version" if at > live else ", not running yet")
        else:
            said = {"EXECUTED": "pull request open, not merged from here" if item in open_now else "closed on GitHub, not merged from here",
                    "PROPOSED": "waits for the user's approval", "APPROVED": "approved, no pull request yet",
                    }.get(item["status"], item["status"].lower())
        lines.append(f"- {f'pull request {item["number"]}: ' if item['number'] else ''}{item['title'][:120]}: {said}")
    steps = []
    for row in rows[:12]:
        event = _event(row, actor_id, name)
        why = {"app.watch.failed": f" (version {row.detail[:7]}): {row.detail.partition(' ')[2][:150]}",
               "app.watch.resolved": f": it {row.detail[:60]}. Who started it is not recorded"}.get(row.action, "")
        chosen = " (someone's choice, not a failure)" if row.action in ("app.run.go_back", "app.run.stop") else ""
        steps.append(f"- {_time(event['at'])} {event['what']}{why}{chosen}{f' (version {event["version"]})' if event['version'] else ''}, "
                     f"{event['who']}")
    trouble = db.scalar(select(AuditEvent).where(
        AuditEvent.workspace_id == workspace_id, AuditEvent.target == project_id,
        AuditEvent.action.in_(("app.watch.failed", "app.watch.resolved"))).order_by(AuditEvent.id.desc()).limit(1))
    parts = ["[What happened in this project (authoritative records; they win over older chat messages)]",
             f"Repository: {name or 'none connected'}"
             + (f". Newest version of its main branch that was read: {newest[:7]}" if newest else "")]
    if files:
        if {"facts.md", "instructions.md"} <= set(files):
            parts.append("This is a chatbot made by MercurivOps. It can answer from the user's own text or PDF files: 'Documents and "
                         "tests' in the app's box in chat adds them, and also updates an older chatbot. No code has to be written for that. "
                         "It gets all of facts.md with every question, and from the documents only the few pieces that fit the question. Both count as facts, neither wins over the other. "
                         "It answers at most 200 questions in 24 hours, for all visitors together, unless DAILY_LIMIT is set in its settings. "
                         "Where it saves every visitor's chat is in app.py: in Postgres when that code uses DATABASE_URL and the app has that database, "
                         "otherwise in the file /data/chats.sqlite3 in the app's Docker volume on this computer. You cannot read that file or that database.")
        workflows = sorted(path for path in files if path.startswith(".github/workflows/"))
        parts.append(f"Files you can read here ({len(files)}{', the first ones of a larger project' if len(files) >= PROJECT_FILES else ''}; "
                     f"pictures, models, very large and secret-looking files are left out): {', '.join(sorted(files))}. A file or folder that is not "
                     "in this list can still be on GitHub, so never say that it is missing there")
        parts.append("GitHub Actions: " + (
            f"checks run on GitHub from {', '.join(workflows)}. A merge from here waits until they pass." if workflows
            else "this repository has no workflow, so GitHub runs no checks."))
    if data:
        parts.append(f"Training data: {data}. You cannot see the rows; the user can open the file or type 'show my data'.")
    if tools:
        parts.append("Tools used here:\n" + "\n".join(f"- {text}" for text in tools))
    if lines:
        parts.append("File changes, newest first:\n" + "\n".join(lines)
                     + (f"\n- {left_out} older changes that were not merged are left out here" if left_out else "")
                     # shortcut: the caller reads the newest 50 changes, raise that when a project has many more.
                     + (f"\nMerged with MercurivOps, per day (a merge made on github.com is not counted): {_per_day(pressed_on)}" if (pressed_on := [
                         (_time(merges[item["id"]]["at"])[:6], item["number"]) for item in changes
                         if item["merged"] and item.get("id") in merges]) else "")
                     + ("\n- Changes before these are not listed here, so do not say that one never happened" if len(changes) >= 50 else ""))
    if on_github is None:
        parts.append(f"Pull requests opened from here and not merged from here: {len(open_now)}. GitHub was not asked now: some "
                     "may be closed there, so do not give this as the number of open ones.")
    else:
        parts.append(f"Open pull requests on GitHub right now, none of them merged ({len(on_github)}{' or more' if len(on_github) == 100 else ''}), "
                     "newest first: " + ("; ".join(
                         f"{pull['number']} {pull['title']} (opened {pull['opened']})" for pull in on_github) or "none")
                     + (f". Opened per day: {_per_day([(pull['opened'], pull['number']) for pull in on_github])}" if len(on_github) > 1 else ""))
    if trouble and trouble.action == "app.watch.failed":
        version, _, reason = trouble.detail.partition(" ")
        parts.append(f"The app has an open problem since {_time(trouble.recorded_at)}: version {version[:7]}. Recorded reason: {reason[:300]}")
    parts.append(numbers_note(rows))
    if steps:
        parts.append("Last steps, newest first (say that one step caused another only when it is written here):\n"
                     + "\n".join(steps))
    if any("exit code 137" in step for step in steps) or (trouble and "exit code 137" in trouble.detail):
        parts.append("Exit code 137 means that it was stopped by force: by a person, by Docker, or because memory ran out. "
                     "Which one is not recorded, so do not name one as the reason.")
    if waits := [item["title"][:120] for item in changes if not item["merged"] and item["status"] == "PROPOSED"]:
        parts.append(f"File changes that wait for the user's approval: {'; '.join(waits)}")
    else:
        # Seen live: the model repeated its own older message about a change that was merged long ago.
        parts.append("No file change waits for approval. An older message in this chat that says one is waiting, or that "
                     "nothing is deployed, is out of date: do not repeat it.")
    parts.append("How a change goes live here: plan, user approves, exact file changes, user approves, pull request, GitHub "
                 "checks (if there is a workflow), user merges, Docker builds and starts it, MercurivOps asks "
                 "/health. If that fails, the version before runs again.")
    return "\n".join(parts)


_WEB = {"flask": "Flask", "fastapi": "FastAPI", "django": "Django", "streamlit": "Streamlit", "gradio": "Gradio",
        "http.server": "Python's own http.server, without a web framework"}
_IMPORT = re.compile(r"^\s*(?:from|import)\s+(http\.server|\w+)", re.MULTILINE)
_SPLIT = re.compile(r"\btrain_test_split\(((?:[^()]|\([^()]*\))*)\)")


def code_facts(documents: list) -> str:
    """What the files say about things the model guessed wrong: the web framework, the pages, and where the accuracy comes from."""
    texts = {str(doc.path): str(doc.text or "") for doc in documents or []}
    code = {path: text for path, text in texts.items() if path.endswith(".py") and "test" not in path.lower()}
    said = []
    for path, text in code.items():
        if used := [_WEB[name] for name in dict.fromkeys(_IMPORT.findall(text)) if name in _WEB]:
            said.append(f"{path} serves its pages with {' and '.join(used)}.")
        if pages := pages_in(text):
            said.append(f"Pages in the code of {path}: {', '.join(pages[:20])}. A page that only a README or an open pull request names is not in it.")
    split = next((found for text in code.values() if (found := _SPLIT.search(text))), None)
    if split:
        try:
            measured = json.loads(texts.get("metrics.json") or "{}")
            rows, accuracy = int(measured["rows"]), float(measured["accuracy"])
        except (ValueError, TypeError, KeyError):
            rows, accuracy = 0, 0.0
        size = re.search(r"\btest_size\s*=\s*([^,\s]+)", split[1])
        part = size[1] if size else "0.25"  # what scikit-learn takes when nothing is given
        held = math.ceil(rows * float(part)) if rows and "train_size" not in split[1] and re.fullmatch(r"0?\.\d+", part) else 0
        right = round(accuracy * held)
        said.append("The accuracy is measured only on rows that were held back from training"
                    + (f": {held} of the {rows} rows" if held else ", not on all rows")
                    + (f". {accuracy} means {right} of {held} right" if held and abs(right / held - accuracy) < 0.001 else "") + ".")
    for path in ("metrics.json", "scores.json"):
        if 0 < len(texts.get(path, "")) <= 400:
            said.append(f"Recorded results, {path}: {' '.join(texts[path].split())}")
    return "\n[Read from the project's files]\n" + "\n".join(said[:10]) if said else ""


_PULLS = re.compile(r"\bpull requests\s+((?:#?\d+(?!\d)(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s+to\s+)?)+)(?!\s*(?:days?|hours?|minutes?|weeks?|times?|files?)\b)"
                    r"|\b(?:pull request|PR)\s+(#?\d+)", re.IGNORECASE)
_VERSION = re.compile(r"\b[Vv]ersion\s+[`*]*([0-9a-f]{7,40})\b[`*]*(\s+(?:is (?:now |currently )?(?:running|live)|runs)\b)?")
_MAYBE = re.compile(r"\b(?:if|when|once|while|after|until|unless|whether|only|not|n['\u2019]t|start|stopped)\b", re.IGNORECASE)


def correct_from_records(answer: str, *, url: str, version: str, waiting: bool, facts: str = "",
                         pulls: set[int] | None = None, stopped: tuple[str, ...] = ()) -> str:
    """Say so on top when an answer contradicts what the records show. The answer itself is not rewritten.

    ``facts`` is what the model was given with the question, ``pulls`` every pull request number that is known (None:
    the list is not complete, so no number is doubted) and ``stopped`` the tools that do not run now.
    """
    notes = []
    if url and _NOT_LIVE.search(answer):
        notes.append(f"the app is deployed: version {version[:7]} runs now at {url}")
    if not waiting and _STILL_WAITING.search(answer):
        notes.append("no file change is waiting for your approval")
    if pulls is not None:
        named = {int(number) for many, one in _PULLS.findall(answer) for number in re.findall(r"\d+", many or one)}
        asked = {int(number) for number in re.findall(r"\d{1,6}", facts.rpartition("\n")[2])}
        if unknown := sorted(named - pulls - asked):
            notes.append(f"I have no record of pull request {', '.join(map(str, unknown))} in this project")
    if facts:
        for found, runs in _VERSION.findall(answer):
            if found[:7] not in facts:
                notes.append(f"I have no record of version {found[:7]}" + (f". Version {version[:7]} runs now" if url else ""))
                break
            if runs and url and not version.startswith(found[:7]):
                notes.append(f"version {version[:7]} runs now, not {found[:7]}")
                break
    for tool in stopped:
        if any(re.search(rf"\b{tool}\b.{{0,30}}\b(?:is|are)\s+(?:\w+\s+)?(?:running|on|up|live|started|available)\b", sentence, re.IGNORECASE)
               and not _MAYBE.search(sentence) for sentence in re.split(r"[.!?\n;]", answer)):
            notes.append(f"{tool} is stopped now. You start it in Connectors")
    return f"> **Correction from the records:** {'; '.join(notes)}.\n\n{answer}" if notes else answer


def _event(row: AuditEvent, actor_id: str, repository: str) -> dict[str, Any]:
    detail = row.detail.removesuffix(AUTO)
    what, note, failed = STEPS[row.action], "", row.decision == "denied"
    who = "Auto-approve" if row.detail.endswith(AUTO) else "You" if row.actor_id == actor_id else "A teammate"
    if row.action == "app.run.result":
        state, _, reason = detail.partition(": ")
        what, note, failed, who = RESULTS.get(state, state), reason, state in BAD, "MercurivOps"
    elif row.action.startswith("app.watch."):
        who = "MercurivOps"
    elif row.action.startswith("app.services."):
        failed, note = detail.startswith("FAILED"), detail.removeprefix("FAILED: ")
        who = "MercurivOps" if row.actor_id == "app-watch" else who
    elif row.action == "app.test_copy.remove":
        note, who = detail, "MercurivOps" if row.actor_id == "app-watch" else who
    elif row.action == "app.security":
        failed, note = detail.startswith("FAILED"), detail.removeprefix("FAILED: ")
        who = "MercurivOps" if row.actor_id == "app-watch" else who
    elif row.action == "data.drift":
        note, who = detail, "MercurivOps" if row.actor_id == "data-watch" else who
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
