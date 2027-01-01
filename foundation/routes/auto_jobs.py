"""Auto-approve, worked through by the server, so it goes on when the page is closed.

``next_step`` decides only from what the records show. It never merges and never adds a key. Every step calls the
same function as the button on the page, as the person who turned it on and only while that sign-in lasts.
"""
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, update

from foundation import agents
from foundation.audit_log import auto_approved
from foundation.identity import bind_session_principal
from foundation.store import AgentRun, AutoJobRecord, ChatGoalRecord, ChatMessage, Conversation, Project, Session

logger = logging.getLogger(__name__)

AUTO_TRIES = 3
START_CHECKS = 120  # GitHub can take a minute or two to list a new check
WAIT_CHECKS = 20 * 60
GOES_ON = ("WORKING", "YOU")
PLAN_WAITS = ("APPROVAL_REQUIRED_AT_CREATION", "APPROVAL_REQUESTED", "PENDING_APPROVAL", "AWAITING_APPROVAL")
PLAN_ENDED = ("APPROVED", "APPROVAL_EXPIRED", "CANCELLED")
AGAIN = "No file changes were saved. If the plan is approved, save its exact edits now. If not, make the plan."
# Work on a cluster the person already has (restart, scale, pods) is the agent's, not a new run. As in lib/goal-request.ts.
KUBERNETES = re.compile(r"\b(kubernetes|k8s)\b", re.IGNORECASE)
CLUSTER_WORK = re.compile(r"\b(restart\w*|roll\w*|scale|pods?|namespaces?|deployments?|cluster|logs?)\b", re.IGNORECASE)


class AutoApprove(BaseModel):
    on: bool
    kubernetes: bool = False


def _fix(change: dict[str, Any], problem: str) -> dict[str, Any]:
    return {"do": "fix", "say": "Asking for a fix.",
            "request": f"{problem} Read the repository again and make a new plan for the same change, with every part of it, "
                       f"so this is fixed: {change['title']}."}


def _you(say: str, why: str) -> dict[str, Any]:
    return {"do": "you", "say": say, "why": why}


def _stop(say: str, why: str) -> dict[str, Any]:
    return {"do": "stop", "say": say, "why": why}


def _wait(say: str) -> dict[str, Any]:
    return {"do": "wait", "say": say}


def next_step(seen: dict[str, Any], memory: dict[str, Any]) -> dict[str, Any]:
    """What to do next. ``why`` is the fixed reason for Slack, which never gets names, code or output."""
    if seen.get("busy"):
        return _wait("Working…")
    if seen.get("plan"):
        return {"do": "approve-plan", "say": "Plan approved. Preparing the exact changes…"}
    change = seen.get("change")
    if "after" in memory and (change["id"] if change else "") == memory["after"]:
        # Seen live: the model wrote "Saving the edits now:" and ended there.
        return _stop("No new file changes were prepared. Read the last reply.", "no new file changes were prepared") \
            if memory.get("again") else {"do": "again", "say": "Nothing was saved. Asking once more.", "request": AGAIN}
    if not change:
        return _wait("Ask for a change and I'll carry on from there.")
    more = memory.get("tries", 0) < AUTO_TRIES
    if change["status"] in ("PROPOSED", "APPROVED"):
        if change.get("changes_workflows"):
            return _you("This changes GitHub workflows. Read it and open the pull request yourself.", "the change touches GitHub workflows")
        if change.get("outside_plan"):
            return _you(f"It changes files the plan did not name ({', '.join(change['outside_plan'])}). Read them and open the "
                        "pull request yourself.", "the change touches files that the plan did not name")
        if change.get("review_problems"):
            return _fix(change, f"The automatic check found problems: {' '.join(change['review_problems'])}") if more else _you(
                "The automatic check still finds problems. Read the lines before opening.", "the automatic check still finds problems")
        tests = change.get("tests")
        if not tests:
            return {"do": "test-change", "say": "Running your tests on this change first."}
        if tests["state"] == "RUNNING":
            return _wait("Running your tests on this change…")
        if tests["state"] == "TESTS_FAILED":
            return _fix(change, f"The project's tests fail with these changes:\n{tests['detail'][-1500:]}\n"
                                "Never remove or weaken a test to make it pass.\n") if more else _you(
                "The tests still fail. Read the changes before opening.", "the tests still fail")
        # Asked for once only: a change that keeps the behaviour has no test that could fail without it.
        if tests.get("weak") and not memory.get("tries"):
            return _fix(change, f"{tests['weak']} Make the test fail without the change.")
        return {"do": "open", "say": "Opening the pull request. This can take a minute."}
    if change["status"] == "EXECUTING":
        if seen["now"] - memory.get("opening", seen["now"]) > 300:
            return _stop("Opening the pull request was cut off. Read the note on the change.", "opening the pull request was cut off")
        return _wait("Opening the pull request…")
    if change["status"] != "EXECUTED":
        return _stop("These changes cannot be opened. Read the note on them.", "the changes cannot be opened")

    number = (change.get("pull") or {}).get("number")
    if not change.get("merged"):
        waited = seen["now"] - memory["seen"]["at"] if memory.get("seen", {}).get("id") == change["id"] else 0
        merge = f"Press “Merge pull request”{f' for pull request {number}' if number else ''} when you're ready."
        if not seen.get("checks"):
            return _wait("Reading the checks…")
        verdict, reason = seen["checks"]["verdict"], seen["checks"]["reason"]
        if verdict == "VERIFIED":
            return {**_you(f"Checks passed. {merge}", ""), "ready": number}
        if verdict == "NOT_RUN":
            return _wait("Waiting for GitHub checks to start…") if waited < START_CHECKS else _you(
                f"No GitHub check ran, so nothing is proven. {merge}", f"no GitHub check ran on pull request {number}")
        if verdict == "PENDING":
            return _wait("GitHub checks are running…") if waited < WAIT_CHECKS else _stop(
                "The checks have run for 20 minutes. Look at them on GitHub.", "the GitHub checks take longer than 20 minutes")
        if verdict != "FAILED":
            return _you(f"{reason} {merge}", f"the checks on pull request {number} need a look")
        if not more:
            return _stop(f"Checks still fail after {AUTO_TRIES} fixes. {reason}", f"the checks still fail after {AUTO_TRIES} fixes")
        commit, tests = change.get("commit") or "", seen.get("tests")
        if not tests or tests["commit"] != commit or not tests["state"]:
            return {"do": "test", "commit": commit, "say": "A check failed. Running the tests on this computer to see why."}
        if tests["state"] == "RUNNING":
            return _wait("Running the tests on this computer…")
        found = {"TESTS_FAILED": f"The tests fail here:\n{tests['detail'][-1500:]}",
                 "TESTS_PASSED": "The tests pass on this computer, so look at how the GitHub check is set up.",
                 }.get(tests["state"], f"The tests could not run here: {tests['detail'][-300:]}")
        return _fix(change, f"The checks on pull request {number} failed: {reason}\n{found}\n")

    version, app = change.get("merge_sha") or "", seen.get("app")
    if not app:
        return _wait("Looking at the app…")
    if app["state"] in ("BUILDING", "WORKING"):
        return _wait("Building and starting the app…")
    # A later merge may sit on top, so the newer commit we started counts too. The old version still answering does not.
    answering = app["state"] == "HEALTHY" and version and (
        app["commit"].startswith(version) or (memory.get("ran") == version and app["commit"] == memory.get("ran_commit")))
    if not answering:
        if missing := seen.get("missing"):
            return _you(f"This app asks for {', '.join(missing)}. Type {'it' if len(missing) == 1 else 'them'} in “Settings and keys”; "
                        "I never add keys.", "the app needs a key that only you can type")
        if memory.get("ran") != version:
            return {"do": "run", "commit": version, "say": "Running the merged version."}
        return _fix(change, f"After the merge the new version did not run: {app['detail'] or app['state']}") if more else _stop(
            f"The new version still does not run. {app['detail']}", "the new version still does not run")
    slack = seen.get("slack")
    if slack and slack["connected"] and not slack["on"]:
        return {"do": "alerts", "say": "Turning alerts on."}
    return {"do": "done", "say": "Finished: the new version started and answered."
            + (" Connect Slack if you want alerts." if slack and not slack["connected"] else "")}


def approved_request(plan_id: str, digest: str) -> str:
    """The same order as ``startPlan`` on the page."""
    return (f"Approved plan {plan_id} (digest {digest}) by Auto-approve. Call retrieve_repository_evidence with each file's path to get "
            "its full text, then save the exact edits with propose_plan_changes so I can review them before a pull request is opened. "
            "Call it even when the plan mentions a pull request: it only saves them here, and I open the pull request with a button. If "
            "that tool is not available, show the complete file changes here in chat. Do not apply anything to a live system.")


def install_auto_job_routes(router: APIRouter, *, auth: Callable, get_db: Callable, session_factory: Callable,
                            authorize_owner: Callable, conversation_of: Callable, membership: Callable, stopped: Callable,
                            repo_of: Callable, approval_of: Callable, methods: Any, chat: Callable, chat_input: Callable,
                            record_audit: Callable, alerts: Any) -> Callable[[], None]:
    """The switch, the list of jobs, and the function that the server repeats to work on them."""
    started = int(time.time())
    buttons = {(next(iter(route.methods)), route.path): route.endpoint for route in router.routes}
    of_chat = "/workspaces/{workspace_id}/conversations/{conversation_id}"
    of_project = "/workspaces/{workspace_id}/projects/{project_id}"
    working: set[str] = set()  # one step at a time for each chat
    looked: dict[str, dict[str, Any]] = {}  # what was last read from GitHub; lost at a restart and then read again

    def last_run(db, job: AutoJobRecord) -> AgentRun | None:
        return db.scalar(select(AgentRun).where(
            AgentRun.workspace_id == job.workspace_id, AgentRun.user_id == job.user_id,
            AgentRun.conversation_id == job.conversation_id, AgentRun.use_case_id != "document_review",
        ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc()).limit(1))

    @router.post(of_chat + "/auto-approve")
    def auto_turn(workspace_id: str, conversation_id: str, body: AutoApprove,
                  session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Turns the job on or off. The approvals it gives are marked one by one."""
        conversation = conversation_of(db, session, workspace_id, conversation_id)
        if not conversation.project_id:
            raise HTTPException(409, "This chat has no project.")
        authorize_owner(db, session, workspace_id, conversation.project_id)
        at = int(time.time())
        job = AutoJobRecord(
            conversation_id=conversation.id, workspace_id=workspace_id, project_id=conversation.project_id, user_id=session.user_id,
            session_id=session.principal.credential_id, state="WORKING" if body.on else "OFF", said="", started_at=at, updated_at=at,
            memory_json="{}")
        run = last_run(db, job)
        # An answer that ended before this moment is not one that a restart cut off.
        job.memory_json = json.dumps({"tries": 0, "kubernetes": body.kubernetes,
                                      "old": run.id if run and run.status != "ACTIVE" else ""})
        db.merge(job)
        record_audit(db, workspace_id, session.user_id, "chat.auto_approve", conversation.id, "allowed",
                     "on" if body.on else "off", conversation_id=conversation.id)
        db.commit()
        looked.pop(conversation.id, None)
        return {"on": body.on, "state": job.state, "said": "", "run": ""}

    @router.get(of_chat + "/auto-approve")
    def auto_read(workspace_id: str, conversation_id: str,
                  session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        conversation = conversation_of(db, session, workspace_id, conversation_id)
        job = db.get(AutoJobRecord, conversation.id)
        if job is None:
            return {"on": False, "state": "OFF", "said": "", "run": ""}
        run = last_run(db, job)
        return {"on": job.state in GOES_ON, "state": job.state, "said": job.said, "run": run.id if run else ""}

    @router.get("/workspaces/{workspace_id}/auto-jobs")
    def auto_list(workspace_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """The person's own jobs that work or wait, and those that stopped in the last day."""
        membership(db, session, workspace_id)
        rows = db.execute(select(AutoJobRecord, Conversation.title, Project.name).join(
            Conversation, Conversation.id == AutoJobRecord.conversation_id).join(Project, Project.id == AutoJobRecord.project_id).where(
            AutoJobRecord.workspace_id == workspace_id, AutoJobRecord.user_id == session.user_id,
            AutoJobRecord.state.in_((*GOES_ON, "STOPPED"))).order_by(AutoJobRecord.updated_at.desc()).limit(50)).all()
        return [{"conversation_id": job.conversation_id, "project_id": job.project_id, "project": name, "title": title,
                 "state": job.state, "said": job.said, "updated_at": job.updated_at}
                for job, title, name in rows if job.state in GOES_ON or job.updated_at > time.time() - 86400]

    def signed_in(db, job: AutoJobRecord):
        return bind_session_principal(db, db.get(Session, job.session_id), methods=methods)

    def press(job: AutoJobRecord, method: str, path: str, body: dict[str, Any] | None = None, **ids: str) -> Any:
        button = buttons[method, path]
        given: dict[str, Any] = {"workspace_id": job.workspace_id, **ids}
        given["conversation_id" if path.startswith(of_chat) else "project_id"] = (
            job.conversation_id if path.startswith(of_chat) else job.project_id)
        if body is not None:
            given["body"] = button.__annotations__["body"](**body)
        auto_approved.set(method == "POST")
        with session_factory() as db:
            return button(**given, session=signed_in(db, job), db=db)

    def note(job: AutoJobRecord, memory: dict[str, Any], state: str, said: str, slack: str = "") -> bool:
        """Saves where the job is. False when the person turned it off or on again meanwhile."""
        new = bool(slack) and memory.get("told") != slack
        if new:
            memory["told"] = slack
        with session_factory() as db:
            kept = db.execute(update(AutoJobRecord).where(
                AutoJobRecord.conversation_id == job.conversation_id, AutoJobRecord.started_at == job.started_at,
                AutoJobRecord.state.in_(GOES_ON),
            ).values(state=state, said=said[:1000], memory_json=json.dumps(memory), updated_at=int(time.time()))).rowcount
            name = db.scalar(select(Project.name).where(Project.id == job.project_id))
            db.commit()
        if kept and new:
            alerts.tell(job.workspace_id, f"{name}: {slack}")
        return bool(kept)

    def ask(job: AutoJobRecord, request: str, mode: str = "plan") -> None:
        auto_approved.set(False)
        with session_factory() as db:
            session = signed_in(db, job)
            session.in_process = True  # read by ``chat``: the answer comes back in parts, not as a web response
            for _part in chat(job.workspace_id, chat_input(
                    question=request[:3000], conversation_id=job.conversation_id, mode=mode, task_type="coding"), session, db):
                pass  # the answer and its plan are saved by the chat itself

    def cut_off(db, job: AutoJobRecord, memory: dict[str, Any], run: AgentRun | None) -> dict[str, Any] | None:
        """An answer that a restart ended is asked for again, twice at most."""
        if run is None or run.id == memory.get("old"):
            return None
        if run.status == "ACTIVE" and run.created_at < started:
            run.status = "CANCELLED"
            db.commit()
        if run.status != "CANCELLED" or run.cancel_requested:
            if run.status != "ACTIVE":
                memory.pop("cut", None)
            return None
        question = db.scalar(select(ChatMessage.text).where(
            ChatMessage.conversation_id == job.conversation_id, ChatMessage.role == "user").order_by(ChatMessage.id.desc()).limit(1)) or ""
        approved = question.startswith("Approved plan ")
        if not approved and run.agent_role != agents.role_for_task("coding"):
            return None
        if memory.get("cut", 0) >= 2:
            return _stop("The answer was cut off again. Ask for the change once more.", "an answer was cut off")
        if approved:
            approval = approval_of(db, job.workspace_id, job.user_id, job.conversation_id)
            if approval is None or approval["expired"]:
                question, approved = AGAIN, False
        return {"do": "ask", "say": "MercurivOps was restarted during an answer. Asking again.", "request": question,
                "mode": "execute" if approved else "plan"}

    def waiting_plan(db, job: AutoJobRecord, run: AgentRun | None) -> dict[str, Any] | None:
        """The plan that the card on the page asks about. One for code that has changed since is not offered there either."""
        if run is None:
            return None
        repo = repo_of(db, job.workspace_id, job.project_id)
        plans = press(job, "GET", of_chat + "/runs/{run_id}/events", run_id=run.id, after=0)["drafted_plans"]
        return next((plan for plan in plans if plan.get("plan_id") and plan.get("digest") and not plan.get("workflow_id")
                     and plan.get("status") not in PLAN_ENDED
                     and not (plan.get("status") in PLAN_WAITS and plan.get("base_commit") and repo and repo.commit
                              and plan["base_commit"] != repo.commit)), None)

    def read_pull(job: AutoJobRecord, memory: dict[str, Any], change: dict[str, Any], now: float) -> dict[str, Any] | None:
        """Its checks. Merging can happen on GitHub too, so that is asked about now and then."""
        if memory.get("seen", {}).get("id") != change["id"]:
            memory["seen"] = {"id": change["id"], "at": now}
        seen = looked.setdefault(job.conversation_id, {})
        if seen.get("id") != change["id"]:
            seen.update(id=change["id"], merge=now, checks=0, verdict=None)
        waits = job.state == "YOU"  # it can wait for hours, so GitHub is asked less often
        if now - seen["merge"] > (60 if waits else 30):
            seen["merge"] = now
            press(job, "POST", of_project + "/github/proposals/{proposal_id}/merge-state", proposal_id=change["id"])
        if now - seen["checks"] > (300 if waits else 15):
            seen["checks"] = now
            seen["verdict"] = press(job, "GET", of_project + "/github/proposals/{proposal_id}/verification", proposal_id=change["id"])
        return seen["verdict"]

    def read_app(job: AutoJobRecord, kubernetes: bool) -> dict[str, Any]:
        if kubernetes:
            cluster = press(job, "GET", of_project + "/app-run/kubernetes")
            return {"state": "WORKING" if cluster["state"] == "WORKING" else "HEALTHY" if cluster.get("url") else cluster["state"] or "NOT_RUNNING",
                    "commit": cluster.get("commit") or "", "detail": cluster.get("detail") or "", "terraform": False}
        app = press(job, "GET", of_project + "/app-run")
        # Terraform keeps its own result, so why it failed is read from it.
        why = press(job, "GET", of_project + "/app-run/terraform") if app.get("terraform") and app["state"] != "BUILDING" else app
        return {**app, "commit": app.get("commit") or "", "detail": why.get("detail") or ""}

    def look_at(job: AutoJobRecord, memory: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        now = time.time()
        with session_factory() as db:
            run = last_run(db, job)
            if step := cut_off(db, job, memory, run):
                return step, {}
            if run and run.status == "ACTIVE":
                return next_step({"busy": True}, memory), {}
            goal = db.scalar(select(ChatGoalRecord.text).where(ChatGoalRecord.conversation_id == job.conversation_id)) or ""
            seen: dict[str, Any] = {"now": now, "plan": waiting_plan(db, job, run), "run": run.id if run else "", "kubernetes": memory.get(
                "kubernetes") or bool(KUBERNETES.search(goal) and not CLUSTER_WORK.search(goal))}
        changes = press(job, "GET", of_chat + "/change-proposals")["proposals"]
        change = seen["change"] = next((item for item in reversed(changes) if item["status"] != "DISMISSED"), None)
        if "after" in memory and (change["id"] if change else "") != memory["after"]:
            del memory["after"]
            memory.pop("again", None)
        if change and change["status"] == "EXECUTED" and not change["merged"]:
            seen["checks"] = read_pull(job, memory, change, now)
            if seen["checks"] and seen["checks"]["verdict"] == "FAILED":
                seen["tests"] = press(job, "GET", of_project + "/app-run/tests")
        if change and change["merged"]:
            seen["app"] = read_app(job, seen["kubernetes"])
            # Read from GitHub only when the merged version is not the one answering yet.
            if memory.get("ran") != change["merge_sha"] and not (
                    seen["app"]["state"] == "HEALTHY" and seen["app"]["commit"].startswith(change["merge_sha"] or "-")):
                kept = looked.setdefault(job.conversation_id, {})
                if now - kept.get("keys", 0) > 15:
                    kept.update(keys=now, missing=press(job, "GET", of_project + "/settings/needed")["missing"])
                seen["missing"] = kept["missing"]
            slack = press(job, "GET", of_project + "/slack")
            seen["slack"] = {"connected": slack["state"] != "NOT_CONNECTED", "on": slack["on"]}
        return next_step(seen, memory), seen

    def run_merged(job: AutoJobRecord, memory: dict[str, Any], version: str, kubernetes: bool) -> dict[str, Any] | None:
        newest = press(job, "GET", of_project + "/app-run/preview")
        if not newest["has_dockerfile"]:
            return _stop("This version has no Dockerfile, so it cannot run.", "the new version has no Dockerfile")
        tool = "kubernetes" if kubernetes else "terraform" if press(job, "GET", of_project + "/app-run").get("terraform") else ""
        if tool:
            # These two make a plan first, and only that exact plan is applied.
            found = press(job, "GET", f"{of_project}/app-run/{tool}")
            plan = found.get("plan")
            if not plan or plan["commit"] != newest["commit"] or plan.get("remove"):
                if memory.get("planned") == version:
                    return _stop(found.get("detail") or "The plan for running it could not be made. Look at the card.",
                                 "the plan for running it could not be made")
                press(job, "POST", f"{of_project}/app-run/{tool}/plan", {"commit": newest["commit"]})
                memory["planned"] = version
                return None
            press(job, "POST", f"{of_project}/app-run/{tool}/apply", {"digest": plan["digest"]} if kubernetes else
                  {"proposal": plan["id"], "digest": plan["digest"], "replaces": plan["replaces"]})
        else:
            press(job, "POST", of_project + "/app-run/run", {"commit": newest["commit"], "create": True})  # with the database it asks for
        memory.update(ran=version, ran_commit=newest["commit"])
        return None

    def act(job: AutoJobRecord, memory: dict[str, Any], step: dict[str, Any], seen: dict[str, Any]) -> dict[str, Any] | None:
        """Presses one button. What comes back, if anything, is how the job ends."""
        do, change = step["do"], seen.get("change")
        here = {"proposal_id": change["id"]} if change else {}
        one = of_project + "/github/proposals/{proposal_id}"
        if do == "ask":
            memory["cut"] = memory.get("cut", 0) + 1
            if note(job, memory, "WORKING", step["say"]):
                ask(job, step["request"], step["mode"])
        elif do == "approve-plan":
            plan = seen["plan"]
            memory.update(after=change["id"] if change else "", worked=True)
            if note(job, memory, "WORKING", step["say"]):
                done = press(job, "POST", of_chat + "/runs/{run_id}/plans/{plan_id}/approve", {"digest": plan["digest"]},
                             run_id=seen["run"], plan_id=plan["plan_id"])
                ask(job, approved_request(plan["plan_id"], done["digest"]), "execute")
        elif do == "test-change":
            press(job, "POST", of_project + "/app-run/tests/change", {"proposal": change["id"]})
        elif do == "open":
            memory.update(worked=True, opening=seen["now"])
            if note(job, memory, "WORKING", step["say"]):
                if change["status"] == "PROPOSED":
                    press(job, "POST", one + "/approve", {}, **here)
                press(job, "POST", one + "/execute", {
                    # The same fixed id the button uses, so the two can never open two pull requests.
                    "operation_id": f"op_chat_{change['id'][-12:]}", "commit_message": change["title"], "pr_title": change["title"],
                    "pr_body": "Prepared in MercurivOps from a plan approved by Auto-approve. Nobody has merged it."}, **here)
        elif do == "test":
            press(job, "POST", of_project + "/app-run/tests", {"commit": step["commit"]})
        elif do == "fix":
            memory.update(tries=memory.get("tries", 0) + 1, after=change["id"], worked=True)
            if note(job, memory, "WORKING", f"Asking for a fix ({memory['tries']} of {AUTO_TRIES})."):
                ask(job, step["request"])
        elif do == "again":
            memory["again"] = True
            if note(job, memory, "WORKING", step["say"]):
                ask(job, step["request"])
        elif do == "run":
            memory["worked"] = True
            return run_merged(job, memory, step["commit"], seen["kubernetes"])
        elif do == "alerts":
            press(job, "POST", of_project + "/slack/alerts", {"on": True})
        return None

    def allowed(job: AutoJobRecord) -> str:
        """Why the job may not go on, or nothing."""
        with session_factory() as db:
            try:
                session = signed_in(db, job)
            except HTTPException:
                return "Your sign-in ended. Sign in and turn Auto-approve on again to go on."
            try:
                authorize_owner(db, session, job.workspace_id, job.project_id)
            except HTTPException:
                return "You are no longer an owner here, so Auto-approve stopped."
            return "The emergency stop is on, so Auto-approve stopped." if stopped(db, job.workspace_id) else ""

    def work(job: AutoJobRecord) -> None:
        memory = json.loads(job.memory_json)
        rest = looked.setdefault(job.conversation_id, {})
        try:
            if why := allowed(job):
                note(job, memory, "STOPPED", why, "I stopped, because your sign-in, your role or the emergency stop ended it.")
                return
            step, seen = look_at(job, memory)
            step = act(job, memory, step, seen) or step
            rest["failures"] = 0
            slack, state = "", "WORKING"
            if step["do"] == "done":
                # Turned on in a chat whose work was finished before: it waits for the next change.
                state, slack = ("DONE", "Finished, the new version runs.") if memory.get("worked") else ("WORKING", "")
            elif step["do"] in ("you", "stop"):
                state = "YOU" if step["do"] == "you" else "STOPPED"
                slack = (f"Pull request {step['ready']} is ready to merge." if step.get("ready")
                         else f"I stopped, because {step['why']}. Open MercurivOps to go on.")
            if slack or (state, step["say"], json.dumps(memory)) != (job.state, job.said, job.memory_json):
                note(job, memory, state, step["say"], slack)
        except Exception as error:
            refused = isinstance(error, HTTPException) and error.status_code < 500
            detail = error.detail if isinstance(error, HTTPException) else "Something did not answer. Trying again."
            say = str(detail.get("reason") if isinstance(detail, dict) else detail)
            if not refused:
                logger.warning("auto_job.waits chat=%s error=%s", job.conversation_id, type(error).__name__, exc_info=not isinstance(error, HTTPException))
            # A busy builder is only a wait. A refusal three times in a row ends it, and no answer for about 20 minutes does too.
            if "being built" not in say:
                rest["failures"] = rest.get("failures", 0) + 1
            if not refused:
                rest["until"] = time.time() + 30
            ended = rest.get("failures", 0) >= (3 if refused else 40)
            note(job, memory, "STOPPED" if ended else "WORKING", say, "I stopped, because a step was refused. Open MercurivOps to go on." if ended else "")
        finally:
            working.discard(job.conversation_id)

    def look() -> None:
        with session_factory() as db:
            jobs = list(db.scalars(select(AutoJobRecord).where(AutoJobRecord.state.in_(GOES_ON))))
            db.expunge_all()
        for job in jobs:
            if job.conversation_id not in working and looked.get(job.conversation_id, {}).get("until", 0) < time.time():
                working.add(job.conversation_id)
                threading.Thread(target=work, args=(job,), name="auto-job", daemon=True).start()

    return look
