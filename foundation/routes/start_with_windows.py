"""The switch that starts MercurivOps and Docker when the owner signs in to Windows. It is one file in their Startup folder."""
import ctypes
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
DOCKER = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Docker/Docker/Docker Desktop.exe"


class Switch(BaseModel):
    on: bool


def startup_file() -> Path:
    return Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs/Startup/MercurivOps.cmd"


def started_by_store_app() -> bool:
    """Windows gives such a program its own copy of AppData, so a file written there never starts anything."""
    return ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(ctypes.c_uint32(0)), None) != 15700  # APPMODEL_ERROR_NO_PACKAGE


def start_commands() -> str:
    script = str(ROOT / "scripts/start-local.ps1").replace("%", "%%")
    docker = f'start "" "{str(DOCKER).replace("%", "%%")}"\r\n' if DOCKER.is_file() else ""
    return (f'@echo off\r\nchcp 65001 >nul\r\n{docker}start "" /min powershell -NoProfile -ExecutionPolicy RemoteSigned '
            f'-WindowStyle Hidden -File "{script}" -NoBrowser\r\n')


def install_start_with_windows_routes(router: APIRouter, *, auth: Callable, get_db: Callable, membership: Callable,
                                      record_audit: Callable, hosted: bool) -> None:
    path = "/workspaces/{workspace_id}/start-with-windows"
    possible = sys.platform == "win32" and not hosted

    @router.get(path)
    def read(workspace_id: str, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        membership(db, session, workspace_id, owner=True)
        return {"possible": possible, "on": possible and startup_file().is_file()}

    @router.put(path)
    def turn(workspace_id: str, body: Switch, session: Annotated[Any, Depends(auth)], db: Annotated[Any, Depends(get_db)]):
        membership(db, session, workspace_id, owner=True)
        if not possible:
            raise HTTPException(409, "This works only when MercurivOps runs on your own Windows computer.")
        if started_by_store_app():
            raise HTTPException(409, "Another app started MercurivOps, so Windows would not see this switch. Stop MercurivOps, start it "
                                     "from PowerShell with scripts\\start-local.ps1, and try again.")
        try:
            if body.on:
                startup_file().write_bytes(start_commands().encode())
            else:
                startup_file().unlink(missing_ok=True)
        except OSError:
            raise HTTPException(409, "Windows did not allow a change in your Startup folder.") from None
        record_audit(db, workspace_id, session.user_id, "computer.start_with_windows", workspace_id, "allowed", "on" if body.on else "off")
        db.commit()
        return {"possible": True, "on": body.on}
