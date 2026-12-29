"""Slack alerts from the Connectors page. The owner connects, tests, pauses and removes them."""
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from foundation.execution.local_app import AppRunError
from foundation.execution.slack_alerts import SlackAlerts


class Address(BaseModel):
    # Checked in SlackAlerts: a validation error here would repeat the private address back.
    address: str


class Switch(BaseModel):
    on: bool


def install_slack_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                         record_audit: Callable, hosted: bool, slack: SlackAlerts) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/slack"

    def act(db, workspace_id: str, actor_id: str, action: str, work: Callable[[], None]) -> dict[str, Any]:
        if hosted:
            raise HTTPException(409, "Slack alerts work only when MercurivOps runs on your own computer.")
        outcome = "done"
        try:
            work()
        except AppRunError as error:
            outcome = str(error)
            raise HTTPException(409, outcome) from None
        finally:
            record_audit(db, workspace_id, actor_id, action, "slack", "allowed", outcome)
            db.commit()
        return slack.status(workspace_id)

    @router.get(base)
    def slack_status(workspace_id: str, project_id: str,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        try:
            return slack.status(workspace_id)
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    @router.post(base + "/connect")
    def slack_connect(workspace_id: str, project_id: str, body: Address,
                      session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        return act(db, workspace_id, actor_id, "slack.connect", lambda: slack.connect(workspace_id, body.address.strip()))

    @router.post(base + "/test")
    def slack_test(workspace_id: str, project_id: str,
                   session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        return act(db, workspace_id, actor_id, "slack.test", lambda: slack.test(workspace_id))

    @router.post(base + "/alerts")
    def slack_switch(workspace_id: str, project_id: str, body: Switch,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        return act(db, workspace_id, actor_id, f"slack.alerts.{'on' if body.on else 'off'}",
                   lambda: slack.turn(workspace_id, body.on))

    @router.post(base + "/remove")
    def slack_remove(workspace_id: str, project_id: str,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor_id = authorize_owner(db, session, workspace_id, project_id)
        return act(db, workspace_id, actor_id, "slack.remove", lambda: slack.remove(workspace_id))
