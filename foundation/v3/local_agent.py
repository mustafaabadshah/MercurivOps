from __future__ import annotations

import os
import time
from pathlib import Path

from foundation.path_safety import repository_relative_path
from foundation.v3.project_context import ConnectedDevice, DirectoryGrant

SENSITIVE_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "credentials.json"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")


class LocalGrantError(PermissionError):
    """Raised when a local directory operation violates grant, containment, or kill-switch rules."""


class LocalDirectorySandbox:
    """Scoped read-only Local Agent directory boundary with canonical & symlink/junction protection."""

    def __init__(self, *, max_file_bytes: int = 65536) -> None:
        self.max_file_bytes = max_file_bytes
        self.devices: dict[str, ConnectedDevice] = {}
        self.grants: dict[str, DirectoryGrant] = {}

    def enroll_device(self, device: ConnectedDevice) -> ConnectedDevice:
        self.devices[device.device_id] = device
        return device

    def register_grant(self, grant: DirectoryGrant) -> DirectoryGrant:
        device = self.devices.get(grant.device_id)
        if not device or device.status != "enrolled" or device.workspace_id != grant.workspace_id:
            raise LocalGrantError("Device is not enrolled in the requested workspace.")
        canonical = os.path.realpath(grant.canonical_root)
        if not os.path.isdir(canonical):
            raise LocalGrantError("Granted path does not exist or is not a directory.")
        stored = grant.model_copy(update={"canonical_root": canonical})
        self.grants[stored.grant_id] = stored
        return stored

    def revoke_grant(self, grant_id: str, workspace_id: str) -> None:
        grant = self.grants.get(grant_id)
        if not grant or grant.workspace_id != workspace_id:
            raise LocalGrantError("Grant not found in workspace.")
        self.grants[grant_id] = grant.model_copy(update={"revoked": True})

    def _validate_grant(self, grant_id: str, workspace_id: str, kill_switch_state: str) -> DirectoryGrant:
        if kill_switch_state == "emergency_halt":
            raise LocalGrantError("Global emergency halt is active; local agent access is blocked.")
        grant = self.grants.get(grant_id)
        if not grant or grant.workspace_id != workspace_id:
            raise LocalGrantError("Directory grant not found for this workspace.")
        if grant.revoked:
            raise LocalGrantError("Directory grant has been revoked.")
        if grant.expires_at <= time.time():
            raise LocalGrantError("Directory grant has expired.")
        device = self.devices.get(grant.device_id)
        if not device or device.status != "enrolled" or device.workspace_id != workspace_id:
            raise LocalGrantError("Device enrollment invalid or cross-workspace.")
        return grant

    def _resolve_contained_path(self, grant: DirectoryGrant, relative_path: str) -> Path:
        try:
            relative = repository_relative_path(relative_path)
        except ValueError:
            raise LocalGrantError("Read path must be a portable relative path.") from None
        root_real = Path(os.path.realpath(grant.canonical_root))
        candidate_real = Path(os.path.realpath(root_real.joinpath(*relative.parts)))
        try:
            candidate_real.relative_to(root_real)
        except ValueError:
            raise LocalGrantError("Path escapes the granted directory boundary (traversal/symlink/junction blocked).") from None

        name = candidate_real.name.lower()
        if name in SENSITIVE_NAMES or name.endswith(SENSITIVE_SUFFIXES):
            raise LocalGrantError(f"Sensitive file excluded from local agent read: {candidate_real.name}")
        return candidate_real

    def list_files(
        self,
        *,
        grant_id: str,
        workspace_id: str,
        kill_switch_state: str = "normal",
        limit: int = 100,
    ) -> list[str]:
        grant = self._validate_grant(grant_id, workspace_id, kill_switch_state)
        root_real = Path(os.path.realpath(grant.canonical_root))
        files: list[str] = []
        for entry in root_real.rglob("*"):
            if len(files) >= limit:
                break
            if not entry.is_file():
                continue
            try:
                resolved = Path(os.path.realpath(entry))
                rel = resolved.relative_to(root_real).as_posix()
            except ValueError:
                continue
            name = resolved.name.lower()
            if name in SENSITIVE_NAMES or name.endswith(SENSITIVE_SUFFIXES):
                continue
            files.append(rel)
        return sorted(files)

    def read_file(
        self,
        *,
        grant_id: str,
        workspace_id: str,
        relative_path: str,
        kill_switch_state: str = "normal",
    ) -> dict:
        grant = self._validate_grant(grant_id, workspace_id, kill_switch_state)
        target = self._resolve_contained_path(grant, relative_path)
        if not target.is_file():
            raise LocalGrantError("Target path is not a readable file.")
        size = target.stat().st_size
        if size > self.max_file_bytes:
            raise LocalGrantError(f"File exceeds local agent size cap ({size} > {self.max_file_bytes} bytes).")
        return {
            "grant_id": grant.grant_id,
            "path": Path(target).relative_to(Path(os.path.realpath(grant.canonical_root))).as_posix(),
            "size_bytes": size,
            "content": target.read_text(encoding="utf-8", errors="replace"),
        }
