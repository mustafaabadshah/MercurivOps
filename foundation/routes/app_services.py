"""The owner's screen for an app's Postgres, Redis and worker: what runs, backups, restore and removal.

They are made only together with a version that asks for them (see ``app_runs``). Values such as passwords never come out.
"""
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from foundation.execution.app_services import SERVICES, TITLES, new_address, owned
from foundation.execution.local_app import AppRunError
from foundation.store import Project

logger = logging.getLogger(__name__)
RETRY_SECONDS = 3600  # after a daily backup that failed
WATCHER = "app-watch"


class Backup(BaseModel):
    backup: str = Field(pattern=r"^\d{8}-\d{6}$")


class Removal(BaseModel):
    project_name: str


def install_app_services_routes(router: APIRouter, *, base: str, auth: Callable, get_db: Callable, authorize_owner: Callable,
                                record_audit: Callable, session_factory: Callable, require_place: Callable, key_for: Callable,
                                building: Callable, builder: threading.Lock, start: Callable, app_factory: Callable,
                                save_settings: Callable, tell: Callable, name_of: Callable) -> SimpleNamespace:
    """``start`` and ``builder`` are those of the Run button, so a backup never meets an update of the same app."""
    url = base.removesuffix("/app-run") + "/app-services"
    memory: dict[str, dict[str, float]] = {}  # measured by the watcher, because Docker takes seconds to say it
    failed_at: dict[str, float] = {}

    def allow(db, session, workspace_id: str, project_id: str) -> tuple[str, str]:
        actor = authorize_owner(db, session, workspace_id, project_id)
        require_place()
        db.rollback()  # no transaction is held while Docker works
        return actor, key_for(workspace_id, project_id)

    @contextmanager
    def alone() -> Iterator[None]:
        if not builder.acquire(blocking=False):
            raise HTTPException(409, "Another app is being built or started. Try again when it finishes.")
        try:
            yield
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        finally:
            builder.release()

    def view(key: str, db=None, project_id: str = "") -> dict[str, Any]:
        app = app_factory(key)
        try:
            hosts, now = app.services.hosts(app.settings()), app.services.states()
        except AppRunError as error:
            raise HTTPException(409, str(error)) from None
        used = memory.get(key, {})
        shown = [*hosts, *(["worker"] if "worker" in now else [])]
        return {"services": [{"id": host, "name": "Background worker" if host == "worker" else TITLES[host],
                              "running": now.get(host, ("",))[0] == "running", "memory": used.get(host)} for host in shown],
                "backups": app.services.backups(), "folder": str(app.services.folder()), "busy": building(key),
                # To be typed before the data is deleted.
                "project": db.get(Project, project_id).name if db is not None else ""}

    def provide(app: Any, wanted: list[str], workspace_id: str, project_id: str, actor: str) -> None:
        """Make what the owner approved and the app does not have yet. Its address is saved only after it works."""
        saved = app.settings()
        new = {name: new_address(name) for name in wanted if name not in saved}
        if not new:
            return
        app.services.check_room()
        for name, password in owned(new).items():
            app.services.create(name, password)
        save_settings(workspace_id, project_id, new)
        with session_factory() as db:
            record_audit(db, workspace_id, actor, "app.services.create", project_id, "allowed",
                         " and ".join(SERVICES[name].title for name in new))
            db.commit()

    def watch(workspace_id: str, project_id: str, key: str, app: Any) -> None:
        """Measure, and make the daily backup when it is time."""
        memory[key] = app.services.memory()
        if "db" not in memory[key] or not app.services.backup_is_due() \
                or time.monotonic() - failed_at.get(key, -RETRY_SECONDS) < RETRY_SECONDS or not builder.acquire(blocking=False):
            return
        problem = made = ""
        try:
            made = app.services.backup()
            failed_at.pop(key, None)
        except (AppRunError, OSError) as error:
            problem = str(error)
            failed_at[key] = time.monotonic()
            logger.warning("app_services.daily_backup_failed key=%s", key)
        finally:
            builder.release()
        with session_factory() as db:
            record_audit(db, workspace_id, WATCHER, "app.services.backup", project_id, "allowed",
                         f"FAILED: {problem}"[:500] if problem else made)
            db.commit()
            told = [(workspace_id, f"🔴 {name_of(db, project_id)}: the daily backup of the database failed. {problem[:300]}")]
        if problem:
            tell(told)

    def rest(app: Any) -> None:
        """An app that is stopped needs no running database."""
        if not app.current():
            app.services.stop()

    @router.get(url)
    def services_read(workspace_id: str, project_id: str,
                      session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        _actor, key = allow(db, session, workspace_id, project_id)
        return view(key, db, project_id)

    @router.post(url + "/backup")
    def services_backup(workspace_id: str, project_id: str,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        app = app_factory(key)
        if "db" not in app.services.hosts(app.settings()):
            raise HTTPException(409, "This app has no Postgres to back up.")
        with alone():
            app.services.start(app.settings())
            made = app.services.backup()
            rest(app)
        record_audit(db, workspace_id, actor, "app.services.backup", project_id, "allowed", made)
        db.commit()
        return view(key, db, project_id)

    @router.post(url + "/start", status_code=202)
    def services_start(workspace_id: str, project_id: str,
                       session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Start what stopped, and the same version of the app again, because it lost its connection too."""
        actor, key = allow(db, session, workspace_id, project_id)
        found = _current(app_factory(key))
        if not found or not found["beside"]:
            raise HTTPException(409, "The app does not run. Start it with the Run button; its database starts with it.")
        return start(db, workspace_id, actor, key, project_id, lambda app: app.deploy(found["image"]), "app.services.start",
                     "after it stopped")

    @router.post(url + "/restore", status_code=202)
    def services_restore(workspace_id: str, project_id: str, body: Backup,
                         session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        actor, key = allow(db, session, workspace_id, project_id)
        app = app_factory(key)
        if "db" not in app.services.hosts(app.settings()) or body.backup not in {item["name"] for item in app.services.backups()}:
            raise HTTPException(404, "There is no such backup, or the app has no Postgres to put it in.")
        found = _current(app)

        def action(app: Any) -> dict[str, Any]:
            app.services.start(app.settings())
            app.services.backup()  # today's data first; when that fails nothing is touched
            if found:
                app.pause()  # nothing may write while the data is exchanged
            try:
                app.services.restore(body.backup)
                said = ""
            except AppRunError as error:
                said = f"The backup could not be restored, so your data was not changed. {error}"
            rest(app)
            done = app.deploy(found["image"]) if found else {"state": "FAILED" if said else "HEALTHY", "own": not said}
            return {**done, "detail": " ".join(filter(None, (said, done.get("detail", ""))))}

        return start(db, workspace_id, actor, key, project_id, action, "app.services.restore", body.backup)

    @router.post(url + "/delete")
    def services_delete(workspace_id: str, project_id: str, body: Removal,
                        session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        """Only after the owner typed the project's name. The backups stay."""
        actor, key = allow(db, session, workspace_id, project_id)
        if body.project_name.strip() != db.get(Project, project_id).name:
            raise HTTPException(409, "Type the name of the project exactly as it is written here.")
        db.rollback()
        app = app_factory(key)
        settings = app.settings()
        mine = owned(settings)
        if not mine:
            raise HTTPException(409, "This app has no database to delete.")
        with alone():
            if "DATABASE_URL" in mine:
                app.services.start(settings)
                app.services.backup()
            app.stop()
            app.services.delete()
        save_settings(workspace_id, project_id, dict.fromkeys(mine))
        memory.pop(key, None)
        record_audit(db, workspace_id, actor, "app.services.delete", project_id, "allowed",
                     " and ".join(SERVICES[name].title for name in mine))
        db.commit()
        return view(key, db, project_id)

    def facts(workspace_id: str, project_id: str) -> dict[str, Any]:
        return view(key_for(workspace_id, project_id))

    return SimpleNamespace(provide=provide, watch=watch, facts=facts)


def _current(app: Any) -> dict[str, Any] | None:
    try:
        return app.current()
    except AppRunError as error:
        raise HTTPException(409, str(error)) from None
