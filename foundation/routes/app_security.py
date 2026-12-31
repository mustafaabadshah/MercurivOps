"""Look once a day for known security holes in the version that runs, and tell the owner about new serious ones.

A version that was clean when it was built can have a known hole a week later. The image is read by Trivy, never started.
The last result lives in the audit records; there is no table for it.
"""
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from foundation.execution import security_scan
from foundation.execution.local_app import AppRunError
from foundation.store import AuditEvent, Project

logger = logging.getLogger(__name__)
ACTION, WATCHER = "app.security", "app-watch"
DAY, RETRY = 86400, 6 * 3600
SERIOUS = ("CRITICAL", "HIGH")


def last_check(db, workspace_id: str, project_id: str) -> dict[str, Any] | None:
    """The newest result of this project's check, or None when none was made yet."""
    row = db.scalar(select(AuditEvent).where(
        AuditEvent.workspace_id == workspace_id, AuditEvent.action == ACTION, AuditEvent.target == project_id,
    ).order_by(AuditEvent.id.desc()).limit(1))
    return {**json.loads(row.receipt_json or "{}"), "at": row.recorded_at} if row else None


def security_note(found: dict[str, Any] | None, running: str) -> str:
    """For the chat: what the check of the running version said, so it never guesses about known holes."""
    head = "[Daily security check of the running version (authoritative)]\n"
    where = ("MercurivOps makes this check by itself once a day while it runs, and after each new version, and sends a Slack alert about new serious "
             "holes when Slack is connected. 'Status' shows it, with 'Check now'.")
    if not found:
        return f"{head}Not made yet. {where}"
    when = time.strftime("%d %b %H:%M", time.localtime(found["at"]))
    if found.get("problem"):
        return f"{head}The last try, {when}, did not finish: {found['problem'][:200]} So nothing is known; do not say that it is clean. {where}"
    if running and found["version"] != running:
        return f"{head}The version that runs now was not checked yet. {where}"
    own = "; ".join(f"{item['name']} {item['have']} ({item['severity'].lower()}), fixed in {item['fix']}" for item in found["packages"][:10])
    return (f"{head}{when}, version {found['version'][:7]}, by Trivy: {found['serious']} serious known holes that have a fix, {found['total']} known holes "
            f"with a fix in all. {found['base']} of them are in the base system of the image (Linux and Python's own tools), {found['base_serious']} serious. "
            + ("The user presses 'Run the latest version' in the app's box, and MercurivOps builds with the newest base." if found["base_serious"] and found.get("again")
               else "The next new version takes the newest base by itself; running the same version again does not.")
            + (f" In the project's own packages: {own}. For these the user asks here for the newer version in requirements.txt." if own
               else " None are in the project's own packages.") + f" Holes without a fix are not counted. This is only about known holes: never say that the app is safe or secure as a whole. {where}")


def install_app_security_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable, record_audit: Callable,
                                session_factory: Callable, unavailable: Callable[[], str], app_for: Callable, alerts: Any,
                                scan: Callable = security_scan.scan_image) -> Callable[[], None]:
    """Returns the look that ``watch_apps`` repeats: it checks each running app whose last check is a day old or of another version."""
    url = "/workspaces/{workspace_id}/projects/{project_id}/app-security"
    working: set[str] = set()
    one_at_a_time = threading.Lock()  # this computer has little memory

    def check(workspace_id: str, project_id: str, actor: str) -> None:
        app = app_for(workspace_id, project_id)
        found = app.current()
        if not found or not found["running"]:
            raise AppRunError("The app does not run, so there is nothing to check.")
        # Terraform and Kubernetes keep the image of a version, so only a new version brings them the newest base.
        about = {"version": found["commit"], "image": found["image"], "again": not found.get("managed_by")}
        with one_at_a_time:
            working.add(project_id)
            try:
                result = {**about, **scan(app, found["image"])}
            except (AppRunError, ValueError, OSError) as error:
                result = {**about, "problem": str(error)[-300:] or "It stopped unexpectedly."}
            finally:
                working.discard(project_id)
        with session_factory() as db:
            before = last_check(db, workspace_id, project_id) or {}
            new = [name for name in result.get("holes", []) if name not in before.get("holes", [])]
            if result.get("problem"):  # what was told already is kept, so the next check does not tell it again
                result["holes"] = before.get("holes", [])
            said = f"FAILED: {result['problem']}" if result.get("problem") else f"{result['serious']} serious known holes with a fix"
            record_audit(db, workspace_id, actor, ACTION, project_id, "allowed", said, receipt_json=json.dumps(result))
            db.commit()
            project = db.get(Project, project_id)
        if new:
            alerts.tell(workspace_id, f"🟡 {project.name if project else 'Your app'}: {len(new)} new serious security "
                        f"hole{'' if len(new) == 1 else 's'} with a fix in the running version, for example {new[0]}. Open Status in MercurivOps to fix it.")
            alerts.deliver()

    def daily() -> None:
        if unavailable():
            return
        with session_factory() as db:
            projects = db.execute(select(Project.workspace_id, Project.id)).all()
        for workspace_id, project_id in projects:
            found = app_for(workspace_id, project_id).current()
            if not found or not found["running"]:
                continue
            with session_factory() as db:
                last = last_check(db, workspace_id, project_id)
            age = time.time() - last["at"] if last else DAY
            if last and last.get("image") == found["image"] and age < (RETRY if last.get("problem") else DAY):
                continue
            check(workspace_id, project_id, WATCHER)

    def view(db, workspace_id: str, project_id: str) -> dict[str, Any]:
        last = last_check(db, workspace_id, project_id)
        if last:
            last.pop("holes", None)
        return {"last": last, "checking": project_id in working}

    @router.get(url)
    def security_read(workspace_id: str, project_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        return view(db, workspace_id, project_id)

    @router.post(url, status_code=202)
    def security_check(workspace_id: str, project_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = authorize_owner(db, session, workspace_id, project_id)
        if reason := unavailable():
            raise HTTPException(409, reason)
        if working or one_at_a_time.locked():
            raise HTTPException(409, "Another check is running. Try again when it finishes.")
        try:
            found = app_for(workspace_id, project_id).current()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        if not found or not found["running"]:
            raise HTTPException(409, "The app does not run, so there is nothing to check.")

        def work() -> None:
            try:
                check(workspace_id, project_id, actor)
            except Exception:
                logger.exception("app_security.failed project=%s", project_id)
                working.discard(project_id)

        working.add(project_id)
        threading.Thread(target=work, daemon=True).start()
        return view(db, workspace_id, project_id)

    return daily
