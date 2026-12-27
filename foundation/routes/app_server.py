"""Set up the owner's app server from chat. Creating, opening access and removing each need their own approval."""
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution.app_server import REGION, STACK, AppServer
from foundation.execution.local_app import AppRunError


class SignIn(BaseModel):
    region: str = Field(pattern=REGION)


class CreateApproval(SignIn):
    account: str = Field(pattern=r"^\d{12}$")
    template: str = Field(pattern=r"^[0-9a-f]{64}$")
    alert_email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    monthly_limit_usd: int = Field(ge=1, le=1000)


class RemoveApproval(BaseModel):
    stack: str = Field(pattern=f"^{STACK}$")


def install_app_server_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                              record_audit: Callable, session_factory: Callable, hosted: bool, server: AppServer) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/app-server"

    def act(work: Callable[[], Any]) -> Any:
        if hosted:
            raise HTTPException(409, "A server can be set up only when MercurivOps runs on your own computer.")
        try:
            return work()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None

    def result(workspace_id: str, actor_id: str, action: str) -> Callable[[str], None]:
        def after(outcome: str) -> None:
            with session_factory() as db:
                record_audit(db, workspace_id, actor_id, f"{action}.result", STACK, "allowed", outcome)
                db.commit()
        return after

    @router.get(base)
    def server_status(workspace_id: str, project_id: str,
                      session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        authorize_owner(db, session, workspace_id, project_id)
        return act(server.status)

    def approved(path: str, action: str, describe: Callable[[Any], str], work: Callable, body_type: type):
        def endpoint(workspace_id: str, project_id: str, body: Any,
                     session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
            actor_id = authorize_owner(db, session, workspace_id, project_id)
            # Recorded first: AWS must never be changed without a saved approval.
            act(lambda: None)
            record_audit(db, workspace_id, actor_id, f"{action}.approve", STACK, "allowed", describe(body))
            db.commit()
            act(lambda: work(body, result(workspace_id, actor_id, action)))
            return act(server.status)

        endpoint.__annotations__["body"] = body_type
        router.post(base + path, status_code=202)(endpoint)

    approved("/install-tool", "app.server.install_tool", lambda body: "Amazon.AWSCLI",
             lambda body, after: server.install_tool(after), RemoveApproval)
    approved("/sign-in", "app.server.sign_in", lambda body: body.region,
             lambda body, after: server.sign_in(body.region), SignIn)
    approved("/create", "app.server.create",
             lambda body: f"account={body.account},region={body.region},warn_at_usd={body.monthly_limit_usd}",
             lambda body, after: server.create(account=body.account, region=body.region, email=body.alert_email,
                                               limit=body.monthly_limit_usd, template=body.template, after=after),
             CreateApproval)
    approved("/finish", "app.server.finish", lambda body: "continue", lambda body, after: server.finish(after), RemoveApproval)
    approved("/allow-address", "app.server.allow_address", lambda body: "this computer only",
             lambda body, after: server.allow_this_address(), RemoveApproval)
    approved("/remove", "app.server.remove", lambda body: "owner_approved",
             lambda body, after: server.remove(after), RemoveApproval)
