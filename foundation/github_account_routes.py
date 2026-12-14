"""Account-bound read-only GitHub resources using canonical R1.2 grants."""

import os
import time
import uuid
from dataclasses import asdict
from types import SimpleNamespace

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from foundation.account_routes import account_access_token
from foundation.identity import credential_current
from foundation.store import ResourceGrantRecord, SelfServiceConnectionRecord
from foundation.v3.account_oauth import AccountToken
from foundation.v3.connection_broker import ResourceGrantView, SelfServiceConnectionView, check_resource_authority
from foundation.v3.github_account import GitHubAccountDenied, GitHubReadClient, GitHubReadUnavailable

READ = "github.account.repository.read"


class RepositorySelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    installation_id: int = Field(gt=0)
    repository_id: int = Field(gt=0)


class RepositoryFile(RepositorySelection):
    path: str = Field(min_length=1, max_length=512)
    commit: str = Field(pattern=r"^[a-f0-9]{40}$")


def resource_key(installation_id, repository_id):
    return f"github-repository:{installation_id}:{repository_id}"


def install_github_account_routes(router, *, app, factory, broker, auth, membership, get_db, enforce_control, audit):
    root = "/workspaces/{workspace_id}/connections/v31/{connection_id}/github"
    authenticated, database = Depends(auth), Depends(get_db)

    def account(db, session, workspace_id, connection_id, *, owner=False):
        principal = getattr(session, "principal", None)
        if principal is None or not credential_current(db, principal):
            raise HTTPException(401, "Sign in again before accessing GitHub resources.")
        membership(db, session, workspace_id)
        enforce_control(db, workspace_id, mutating=False)
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        if (not row or row.workspace_id != workspace_id or row.provider_id != "github"
                or row.status != "CONNECTED" or (owner and row.owner_id != session.user_id)):
            raise HTTPException(404, "GitHub account not found.")
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        if view.auth_strategy != "oauth2_pkce" or not view.external_account_id:
            raise HTTPException(409, "Connect a verified GitHub App account in Connectors.")
        return row, view

    def grant_for(db, session, row, view, resource):
        for stored in db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == row.workspace_id, ResourceGrantRecord.connection_id == row.id,
            ResourceGrantRecord.resource_id == resource, ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True)):
            grant = ResourceGrantView.model_validate_json(stored.grant_json)
            if check_resource_authority(db, actor_id=session.user_id, workspace_id=row.workspace_id,
                    connection=view, grant=grant, operation_id=READ)[0]:
                return grant
        raise HTTPException(403, "Select this repository or ask its account owner for a read grant.")

    def client_for(session, workspace_id, connection_id, *, resource=None, control=None):
        with factory() as db:
            row, view = account(db, session, workspace_id, connection_id, owner=resource is None)
            if resource is not None:
                grant_for(db, session, row, view, resource)
            token = account_access_token(app, factory, broker, row)
        # Refresh may have advanced the canonical credential version.
        with factory() as db:
            row, view = account(db, session, workspace_id, connection_id, owner=resource is None)
            version, external_id = view.credential_version, view.external_account_id
        deadline = time.monotonic() + 90

        def admit():
            if control:
                control.check(force=True)
            if time.monotonic() >= deadline:
                raise HTTPException(408, "GitHub read deadline reached; narrow the request.")
            with factory() as db:
                current, current_view = account(db, session, workspace_id, connection_id, owner=resource is None)
                if current_view.credential_version != version or current_view.external_account_id != external_id:
                    raise HTTPException(409, "Account authorization changed. Repeat the read.")
                if resource is not None:
                    grant_for(db, session, current, current_view, resource)
                try:
                    _, current_token = broker.resolve_for_execution(current.credential_ref,
                        workspace_id=workspace_id, owner_id=current.owner_id, connection_id=connection_id,
                        provider_id="github", expected_version=version)
                    # A restored database or replaced credential cannot authorize an already-started read.
                    if AccountToken.model_validate_json(current_token).access_token != token:
                        raise PermissionError("Credential changed")
                except (PermissionError, ValueError):
                    raise HTTPException(409, "Account authorization is unavailable. Reconnect in Connectors.") from None

        try:
            app_id = int(os.environ.get("GITHUB_APP_ID", ""))
            if app_id <= 0:
                raise ValueError("Invalid app identity")
        except ValueError:
            raise HTTPException(503, "The platform administrator must configure the read-only GitHub App.") from None
        admit()
        return GitHubReadClient(token, external_id, app_id,
            transport=getattr(app.state, "github_account_transport", None), admit=admit)

    def provider_read(read):
        try:
            return read()
        except GitHubAccountDenied:
            raise HTTPException(403, "GitHub did not authorize this read. Review the account and repository access.") from None
        except GitHubReadUnavailable:
            raise HTTPException(503, "GitHub could not complete the read. Try again later.") from None

    @router.get(root + "/installations/{installation_id}/repositories")
    def discover(workspace_id: str, connection_id: str, installation_id: int, page: int = 1,
                 session=authenticated, db=database):
        account(db, session, workspace_id, connection_id, owner=True)
        client = client_for(session, workspace_id, connection_id)
        result = provider_read(lambda: client.repositories(installation_id, page=page))
        client.admit()
        return {"repositories": [asdict(item) for item in result["repositories"]], "next_page": result["next_page"]}

    @router.get(root + "/installations")
    def installations(workspace_id: str, connection_id: str, session=authenticated):
        client = client_for(session, workspace_id, connection_id)
        result = provider_read(client.installations)
        client.admit()
        return result

    @router.get(root + "/repositories/selected")
    def selected(workspace_id: str, connection_id: str, session=authenticated, db=database):
        _row, view = account(db, session, workspace_id, connection_id, owner=True)
        result = []
        for stored in db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.workspace_id == workspace_id, ResourceGrantRecord.connection_id == connection_id,
            ResourceGrantRecord.actor_id == session.user_id, ResourceGrantRecord.status == "ACTIVE",
        )):
            parts = stored.resource_id.split(":")
            if (len(parts) == 3 and parts[0] == "github-repository"
                    and all(part.isascii() and part.isdigit() for part in parts[1:])):
                grant = ResourceGrantView.model_validate_json(stored.grant_json)
                if check_resource_authority(db, actor_id=session.user_id, workspace_id=workspace_id,
                        connection=view, grant=grant, operation_id=READ)[0]:
                    result.append({"installation_id": int(parts[1]), "repository_id": int(parts[2]), "grant_id": stored.id})
        return {"repositories": result}

    @router.post(root + "/repositories/select", status_code=201)
    def select_repository(workspace_id: str, connection_id: str, body: RepositorySelection,
                          session=authenticated, db=database):
        account(db, session, workspace_id, connection_id, owner=True)
        enforce_control(db, workspace_id, mutating=True)
        client = client_for(session, workspace_id, connection_id)
        repository = provider_read(lambda: client.repository(body.installation_id, body.repository_id))
        client.admit()
        # Serialize selection with disconnect/reconnect before persisting any resource authority.
        db.execute(update(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.id == connection_id)
                   .values(updated_at=SelfServiceConnectionRecord.updated_at))
        row, view = account(db, session, workspace_id, connection_id, owner=True)
        client.admit()
        resource = resource_key(body.installation_id, body.repository_id)
        stored = db.scalar(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == connection_id, ResourceGrantRecord.workspace_id == workspace_id,
            ResourceGrantRecord.actor_id == session.user_id, ResourceGrantRecord.resource_id == resource,
            ResourceGrantRecord.status == "ACTIVE",
        ).execution_options(populate_existing=True))
        if stored is not None:
            grant_for(db, session, row, view, resource)
            return {"repository": asdict(repository), "status": "selected"}
        # An explicit new selection creates a fresh source. Revoked grants and their derived shares stay revoked.
        grant_id = "rg_gh_" + uuid.uuid4().hex
        grant = ResourceGrantView(grant_id=grant_id, connection_id=connection_id, workspace_id=workspace_id,
            actor_id=session.user_id, provider_id="github", resource_id=resource,
            resource_label=repository.full_name, permitted_operations=[READ],
            granted_by=session.user_id, subject_scope="USER")
        db.add(ResourceGrantRecord(id=grant_id, connection_id=connection_id, workspace_id=workspace_id,
            actor_id=session.user_id, resource_id=resource, status="ACTIVE", grant_json=grant.model_dump_json(),
            updated_at=int(time.time())))
        audit(db, workspace_id, session.user_id, "github.repository.selected", grant_id, "allowed", resource)
        db.commit()
        return {"repository": asdict(repository), "status": "selected"}

    @router.post(root + "/repositories/file")
    def read_file(workspace_id: str, connection_id: str, body: RepositoryFile, session=authenticated):
        client = client_for(session, workspace_id, connection_id,
            resource=resource_key(body.installation_id, body.repository_id))
        evidence = provider_read(lambda: client.file(body.installation_id, body.repository_id, path=body.path, commit=body.commit))
        client.admit()
        return evidence

    def resources(session, workspace_id, project_id=None):
        with factory() as db:
            membership(db, session, workspace_id)
            result = []
            seen: set[tuple[str, int, int]] = set()
            for grant_row in db.scalars(select(ResourceGrantRecord).where(
                ResourceGrantRecord.workspace_id == workspace_id,
                ResourceGrantRecord.status == "ACTIVE",
            ).order_by(ResourceGrantRecord.id).execution_options(populate_existing=True)):
                parts = grant_row.resource_id.split(":")
                if (len(parts) != 3 or parts[0] != "github-repository"
                        or (project_id is not None and grant_row.project_id not in {None, project_id})
                        or not all(part.isascii() and part.isdigit() for part in parts[1:])):
                    continue
                inst_id, repo_id = int(parts[1]), int(parts[2])
                if (grant_row.connection_id, inst_id, repo_id) in seen:
                    continue
                try:
                    row, view = account(db, session, workspace_id, grant_row.connection_id)
                    grant_view = grant_for(db, session, row, view, grant_row.resource_id)
                except HTTPException:
                    continue
                seen.add((row.id, inst_id, repo_id))
                result.append({
                    "context_key": f"{row.id}:{grant_row.resource_id}",
                    "connection_id": row.id,
                    "account": view.display_name,
                    "external_account_id": view.external_account_id,
                    "installation_id": inst_id,
                    "repository_id": repo_id,
                    "resource_id": grant_row.resource_id,
                    "repository_name": grant_view.resource_label or f"installation:{inst_id}/repo:{repo_id}",
                    "grant_id": grant_view.grant_id,
                    "subject_scope": grant_view.subject_scope,
                    "project_id": grant_view.project_id,
                    "is_owner": row.owner_id == session.user_id,
                })
                if len(result) == 50:
                    break
            return result

    @router.get("/workspaces/{workspace_id}/account-resources")
    def list_account_resources(workspace_id: str, project_id: str | None = None, session=authenticated):
        return {"resources": resources(session, workspace_id, project_id)}

    def agent_read(session, workspace_id, arguments, control=None, project_id=None):
        if control:
            control.check(force=True)
        allowed = resources(session, workspace_id, project_id)
        if arguments.kind == "resources":
            return {"resources": allowed, "source": "CURRENT_CANONICAL_GRANTS", "provider_verified": False}
        if not any(item["connection_id"] == arguments.connection_id and item["installation_id"] == arguments.installation_id
                   and item["repository_id"] == arguments.repository_id for item in allowed):
            raise HTTPException(403, "Repository access is unavailable in this context.")
        client = client_for(session, workspace_id, arguments.connection_id,
            resource=resource_key(arguments.installation_id, arguments.repository_id), control=control)
        if arguments.kind == "job_log":
            evidence = provider_read(lambda: client.job_log(arguments.installation_id, arguments.repository_id,
                run_id=arguments.run_id, job_id=arguments.job_id, commit=arguments.commit))
        elif arguments.kind == "file":
            evidence = provider_read(lambda: client.file(arguments.installation_id, arguments.repository_id,
                path=arguments.path, commit=arguments.commit))
        else:
            evidence = provider_read(lambda: client.engineering(arguments.installation_id, arguments.repository_id,
                kind=arguments.kind, commit=arguments.commit, page=arguments.page, run_id=arguments.run_id))
        client.admit()
        return evidence

    return SimpleNamespace(resources=resources, read=agent_read)
