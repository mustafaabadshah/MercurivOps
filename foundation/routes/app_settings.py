"""The owner's screen for a project's settings and keys. Values go in and never come out."""
import time
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from foundation.execution import app_services, app_settings
from foundation.execution.app_services import SERVICES
from foundation.execution.local_app import AppRunError, worker_command
from foundation.store import ProjectSetting, WorkspaceCustomServer, WorkspaceProviderKey

_needed: dict[tuple[str, str], dict[str, Any]] = {}  # (project, commit): a commit never changes


class Setting(BaseModel):
    # Checked in app_settings: a validation error here would repeat the private value back.
    name: str
    value: str


class SettingName(BaseModel):
    name: str


def setting_names(db, workspace_id: str, project_id: str) -> list[str]:
    return list(db.scalars(select(ProjectSetting.name).where(
        ProjectSetting.workspace_id == workspace_id, ProjectSetting.project_id == project_id,
    ).order_by(ProjectSetting.name)))


def settings_reader(session_factory: Callable, unseal: Callable[[str], str]) -> Callable[[str, str], dict[str, str]]:
    """What an app gets when it starts. Only the runner calls this."""
    def read(workspace_id: str, project_id: str) -> dict[str, str]:
        with session_factory() as db:
            rows = db.execute(select(ProjectSetting.name, ProjectSetting.ciphertext).where(
                ProjectSetting.workspace_id == workspace_id, ProjectSetting.project_id == project_id)).all()
        try:
            return {name: unseal(ciphertext) for name, ciphertext in rows}
        except HTTPException:
            raise AppRunError("The saved keys could not be read. Type them again in Settings and keys.") from None
    return read


def settings_writer(session_factory: Callable, seal: Callable[[str], str]) -> Callable[[str, str, dict[str, str | None]], None]:
    """For the addresses MercurivOps makes itself. ``None`` as a value removes that setting."""
    def write(workspace_id: str, project_id: str, values: dict[str, str | None]) -> None:
        with session_factory() as db:
            for name, value in values.items():
                if value is not None:
                    db.merge(ProjectSetting(project_id=project_id, name=name, workspace_id=workspace_id, ciphertext=seal(value),
                                            updated_at=int(time.time())))
                elif row := db.get(ProjectSetting, (project_id, name)):
                    db.delete(row)
            db.commit()
    return write


def install_app_settings_routes(router: APIRouter, *, auth: Callable, get_db: Callable, authorize_owner: Callable,
                                engine_for: Callable, record_audit: Callable, seal: Callable[[str], str],
                                unseal: Callable[[str], str], hosted: bool) -> None:
    base = "/workspaces/{workspace_id}/projects/{project_id}/settings"

    def allow(db, session, workspace_id: str, project_id: str) -> str:
        actor = authorize_owner(db, session, workspace_id, project_id)
        if hosted:
            raise HTTPException(409, "Settings and keys work only when MercurivOps runs on your own computer.")
        return actor

    def made_here(db, workspace_id: str, project_id: str) -> set[str]:
        """The addresses of the app's own Postgres and Redis. They go only together with the data."""
        rows = db.execute(select(ProjectSetting.name, ProjectSetting.ciphertext).where(
            ProjectSetting.workspace_id == workspace_id, ProjectSetting.project_id == project_id,
            ProjectSetting.name.in_(SERVICES))).all()
        try:
            return set(app_services.owned({name: unseal(ciphertext) for name, ciphertext in rows}))
        except HTTPException:  # not readable any more, so the owner has to be able to replace it
            return set()

    def not_made_here(db, workspace_id: str, project_id: str, name: str) -> None:
        if name in made_here(db, workspace_id, project_id):
            raise HTTPException(409, f"MercurivOps made {name} together with this app's {SERVICES[name].title}. "
                                     "To change it, delete that database first, in the app's box.")

    def view(db, workspace_id: str, project_id: str) -> dict[str, Any]:
        rows = db.scalars(select(ProjectSetting).where(
            ProjectSetting.workspace_id == workspace_id, ProjectSetting.project_id == project_id,
        ).order_by(ProjectSetting.name)).all()
        server = db.get(WorkspaceCustomServer, workspace_id)
        made = made_here(db, workspace_id, project_id)
        return {"settings": [{"name": row.name, "updated_at": row.updated_at, "made_here": row.name in made} for row in rows],
                # The owner's own model server, so its address and model need no typing. It holds no key.
                "suggested": {"OPENAI_BASE_URL": server.base_url, "OPENAI_MODEL": server.model} if server else {},
                "model_key": bool(server and db.get(WorkspaceProviderKey, (workspace_id, "custom")))}

    def keep(db, actor: str, workspace_id: str, project_id: str, values: dict[str, str], note: str = "") -> None:
        saved = set(setting_names(db, workspace_id, project_id))
        if len(saved | set(values)) > app_settings.MAX_SETTINGS:
            raise HTTPException(409, f"A project can keep at most {app_settings.MAX_SETTINGS} settings.")
        for name, value in values.items():
            db.merge(ProjectSetting(project_id=project_id, name=name, workspace_id=workspace_id, ciphertext=seal(value),
                                    updated_at=int(time.time())))
            record_audit(db, workspace_id, actor, "app.setting.save", project_id, "allowed",
                         f"{name} {'replaced' if name in saved else 'added'}{note}")
        db.commit()

    @router.get(base)
    def settings_read(workspace_id: str, project_id: str,
                      session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        allow(db, session, workspace_id, project_id)
        return view(db, workspace_id, project_id)

    @router.get(base + "/needed")
    def settings_needed(workspace_id: str, project_id: str,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Names the newest merged code asks for that are not saved yet."""
        allow(db, session, workspace_id, project_id)
        engine, installation_id, repository_id = engine_for(db, session, workspace_id, project_id)
        saved = set(setting_names(db, workspace_id, project_id))
        db.rollback()  # no transaction is held while GitHub is read
        try:
            commit = str(engine.provider.get_repo(installation_id, repository_id)["head_commit"])
            if (project_id, commit) not in _needed:
                files = engine.provider.read_source_tree(installation_id, repository_id, commit)
                while len(_needed) >= 100:
                    _needed.pop(next(iter(_needed)))
                _needed[project_id, commit] = {"missing": app_settings.needed(files), "services": app_services.needed(files),
                                               "worker": worker_command(files)}
        except (ValueError, PermissionError) as error:
            raise HTTPException(409, str(error)) from None
        except Exception:
            raise HTTPException(409, "GitHub could not be read. Try again.") from None
        found = _needed[project_id, commit]
        # Postgres and Redis are not typed: the Run button offers to make them.
        return {"commit": commit, "missing": [name for name in found["missing"] if name not in saved and name not in SERVICES],
                "services": [SERVICES[name].title for name in found["services"] if name not in saved], "worker": found["worker"]}

    @router.post(base)
    def settings_save(workspace_id: str, project_id: str, body: Setting,
                      session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = allow(db, session, workspace_id, project_id)
        try:
            name, value = app_settings.check(body.name, body.value)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        not_made_here(db, workspace_id, project_id, name)
        keep(db, actor, workspace_id, project_id, {name: value})
        return view(db, workspace_id, project_id)

    @router.post(base + "/use-model-key")
    def settings_use_model_key(workspace_id: str, project_id: str,
                               session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Give the app the key the owner already saved for their model server. The key itself is never answered."""
        actor = allow(db, session, workspace_id, project_id)
        server = db.get(WorkspaceCustomServer, workspace_id)
        key = db.get(WorkspaceProviderKey, (workspace_id, "custom"))
        if not server or not key:
            raise HTTPException(409, "There is no saved key for your own model server. Type the key here instead.")
        # All three together: the key belongs to this one address, so it is never paired with another.
        keep(db, actor, workspace_id, project_id, {"OPENAI_API_KEY": unseal(key.ciphertext),
             "OPENAI_BASE_URL": server.base_url, "OPENAI_MODEL": server.model}, " from the workspace's model server")
        return view(db, workspace_id, project_id)

    @router.post(base + "/remove")
    def settings_remove(workspace_id: str, project_id: str, body: SettingName,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor = allow(db, session, workspace_id, project_id)
        row = db.get(ProjectSetting, (project_id, body.name))
        if not row or row.workspace_id != workspace_id:
            raise HTTPException(404, "There is no setting with this name.")
        not_made_here(db, workspace_id, project_id, body.name)
        db.delete(row)
        record_audit(db, workspace_id, actor, "app.setting.remove", project_id, "allowed", f"{row.name} removed")
        db.commit()
        return view(db, workspace_id, project_id)
