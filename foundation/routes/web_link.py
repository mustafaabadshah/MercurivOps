"""Share a running app by a temporary, protected web link. Only its owner opens one, and only by hand.

The addresses the owner types go to Cloudflare and nowhere else: records keep only how many there were.
"""
import threading
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution.local_app import AppRunError
from foundation.execution.web_link import MAX_PEOPLE, WebLinks
from foundation.routes.app_runs import watch_apps


class LinkRequest(BaseModel):
    # Checked in web_link: a validation error here would repeat the addresses.
    emails: list[str] = Field(max_length=MAX_PEOPLE)
    hours: int


def watch_links(links: WebLinks, stop: threading.Event) -> None:
    """Close what an earlier run of MercurivOps left open, then keep an eye on the time and the apps."""
    links.close_all()
    watch_apps(links.tidy, stop)


def install_web_link_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                            record_audit: Callable, session_factory: Callable, stopped: Callable, hosted: bool,
                            links: WebLinks, app_for: Callable[[str, str], Any]) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/web-link"

    def owner(db, session, workspace_id: str, project_id: str) -> str:
        actor = authorize_owner(db, session, workspace_id, project_id)
        if hosted:
            raise HTTPException(409, "Links can be opened only when MercurivOps runs on your own computer.")
        return actor

    @router.get(base)
    def link_status(workspace_id: str, project_id: str,
                    session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        owner(db, session, workspace_id, project_id)
        return links.view(app_for(workspace_id, project_id))

    @router.post(base, status_code=202)
    def link_open(workspace_id: str, project_id: str, body: LinkRequest,
                  session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = owner(db, session, workspace_id, project_id)
        if stopped(db, workspace_id):
            raise HTTPException(403, "Changes are stopped for this workspace.")
        app = app_for(workspace_id, project_id)
        try:
            job = links.begin(app, body.emails, body.hours)
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        people = len(set(body.emails))

        def work() -> None:
            outcome = job()
            with session_factory() as later:
                record_audit(later, workspace_id, actor, "app.link.result", project_id, "allowed", outcome)
                later.commit()

        record_audit(db, workspace_id, actor, "app.link.approve", project_id, "allowed",
                     f"{people} {'person' if people == 1 else 'people'}, {body.hours} hours")
        db.commit()
        threading.Thread(target=work, daemon=True).start()
        return links.view(app)

    @router.post(base + "/close")
    def link_close(workspace_id: str, project_id: str,
                   session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = owner(db, session, workspace_id, project_id)
        app = app_for(workspace_id, project_id)
        try:
            links.close(app)
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        record_audit(db, workspace_id, actor, "app.link.close", project_id, "allowed", "owner_closed")
        db.commit()
        return links.view(app)
