from __future__ import annotations

import difflib
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

EXCLUDED_DIRS = {".git", "node_modules", ".venv", ".venv-agent", "__pycache__", ".next"}
SENSITIVE_NAMES = {".env", ".env.local", ".env.production", "id_rsa", "id_ed25519", "credentials.json"}
SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")


class ExecutionWorkspaceError(PermissionError):
    """Raised when an execution workspace or patch violates containment, conflict, or safety rules."""


class PatchOperation(BaseModel):
    path: str
    operation: Literal["create", "modify"] = "modify"
    content: str
    expected_base_sha256: str | None = None


class ExecutionWorkspace(BaseModel):
    exec_workspace_id: str
    source_root: str
    workspace_root: str
    mode: Literal["disposable_copy", "git_worktree"]
    base_revision: str | None = None
    dirty_source: bool = False
    base_hashes: dict[str, str] = Field(default_factory=dict)
    base_contents: dict[str, str] = Field(default_factory=dict)
    owned_by_mercurivops: bool = True
    created_at: float


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_sensitive_name(name: str) -> bool:
    low = name.lower()
    return low in SENSITIVE_NAMES or low.startswith(".env.") or low.endswith(SENSITIVE_SUFFIXES)


def _safe_git_exe() -> str | None:
    entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != "." and os.path.isabs(p)]
    return shutil.which("git", path=os.pathsep.join(entries))


class ExecutionWorkspaceManager:
    """Manages isolated disposable/worktree execution workspaces and atomic multi-file patches."""

    def __init__(self, *, base_dir: str | Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir else Path(tempfile.gettempdir()) / "mercurivops_exec_ws"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.workspaces: dict[str, ExecutionWorkspace] = {}

    def _validate_target_path(self, root_str: str, rel_path: str) -> Path:
        from foundation.path_safety import repository_relative_path

        try:
            relative = repository_relative_path(rel_path)
        except ValueError:
            raise ExecutionWorkspaceError("Patch path must be a portable relative path.") from None
        root_real = Path(os.path.realpath(root_str))
        candidate_real = Path(os.path.realpath(root_real.joinpath(*relative.parts)))
        try:
            rel = candidate_real.relative_to(root_real)
        except ValueError:
            raise ExecutionWorkspaceError("Patch path escapes execution workspace boundary.") from None
        if any(part == ".git" for part in rel.parts) or _is_sensitive_name(candidate_real.name):
            raise ExecutionWorkspaceError(f"Patching sensitive or .git path is prohibited: {rel_path}")
        return candidate_real

    def create_workspace(
        self,
        source_root: str | Path,
        *,
        prefer_worktree: bool = True,
        max_files: int = 400,
    ) -> ExecutionWorkspace:
        src_real = Path(os.path.realpath(source_root))
        if not src_real.is_dir():
            raise ExecutionWorkspaceError("Source directory does not exist.")

        ws_id = f"ew_{uuid.uuid4().hex[:12]}"
        dest = self.base_dir / ws_id
        mode: Literal["disposable_copy", "git_worktree"] = "disposable_copy"
        base_rev: str | None = None
        dirty = False

        git_exe = _safe_git_exe()
        if prefer_worktree and git_exe and (src_real / ".git").exists():
            head = subprocess.run([git_exe, "-C", str(src_real), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
            status = subprocess.run([git_exe, "-C", str(src_real), "status", "--porcelain"], capture_output=True, text=True, check=False)
            if head.returncode == 0:
                base_rev = head.stdout.strip()
                dirty = bool(status.stdout.strip())
                if not dirty:
                    wt = subprocess.run(
                        [git_exe, "-C", str(src_real), "worktree", "add", "--detach", str(dest), "HEAD"],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if wt.returncode == 0:
                        mode = "git_worktree"

        if mode == "disposable_copy":
            dest.mkdir(parents=True, exist_ok=True)
            copied = 0
            for root, dirs, files in os.walk(src_real):
                dirs[:] = [d for d in dirs if d not in EXCLUDED_DIRS]
                rel_dir = Path(root).relative_to(src_real)
                (dest / rel_dir).mkdir(parents=True, exist_ok=True)
                for fname in files:
                    if _is_sensitive_name(fname):
                        continue
                    src_file = Path(root) / fname
                    if src_file.is_symlink():
                        continue
                    if copied >= max_files:
                        break
                    shutil.copy2(src_file, dest / rel_dir / fname)
                    copied += 1

        base_hashes: dict[str, str] = {}
        base_contents: dict[str, str] = {}
        for entry in dest.rglob("*"):
            if not entry.is_file():
                continue
            rel_posix = entry.relative_to(dest).as_posix()
            if rel_posix.startswith(".git/"):
                continue
            raw = entry.read_bytes()
            base_hashes[rel_posix] = _sha256_bytes(raw)
            if len(raw) <= 65536:
                base_contents[rel_posix] = raw.decode("utf-8", errors="replace")

        ws = ExecutionWorkspace(
            exec_workspace_id=ws_id,
            source_root=str(src_real),
            workspace_root=str(Path(os.path.realpath(dest))),
            mode=mode,
            base_revision=base_rev,
            dirty_source=dirty,
            base_hashes=base_hashes,
            base_contents=base_contents,
            owned_by_mercurivops=True,
            created_at=time.time(),
        )
        self.workspaces[ws_id] = ws
        return ws

    def apply_patch(
        self,
        exec_workspace_id: str,
        edits: list[PatchOperation],
        *,
        max_files: int = 10,
        max_bytes: int = 65536,
        before_write: Callable[[], None] | None = None,
    ) -> dict:
        ws = self.workspaces.get(exec_workspace_id)
        if not ws:
            raise ExecutionWorkspaceError("Execution workspace not found.")
        if not edits or len(edits) > max_files:
            raise ExecutionWorkspaceError(f"Patch must contain between 1 and {max_files} files.")

        validated: list[tuple[PatchOperation, Path]] = []
        total_bytes = 0
        for op in edits:
            encoded = op.content.encode("utf-8")
            total_bytes += len(encoded)
            if total_bytes > max_bytes:
                raise ExecutionWorkspaceError(f"Patch exceeds total byte limit ({max_bytes} bytes).")
            target = self._validate_target_path(ws.workspace_root, op.path)
            if op.operation == "create" and target.exists():
                raise ExecutionWorkspaceError(f"Cannot create existing file: {op.path}")
            if op.operation == "modify":
                if not target.is_file():
                    raise ExecutionWorkspaceError(f"Cannot modify missing file: {op.path}")
                if op.expected_base_sha256:
                    current_hash = _sha256_bytes(target.read_bytes())
                    if current_hash != op.expected_base_sha256:
                        raise ExecutionWorkspaceError(f"Stale base SHA-256 for {op.path}")
            validated.append((op, target))

        changed_files: list[dict] = []
        diffs: list[str] = []
        for op, target in validated:
            if before_write is not None:
                before_write()
            old_text = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = target.with_name(f".mvo_tmp_{uuid.uuid4().hex[:8]}")
            tmp_file.write_bytes(op.content.encode("utf-8"))
            os.replace(tmp_file, target)
            new_hash = _sha256_bytes(target.read_bytes())
            diff_lines = list(
                difflib.unified_diff(
                    old_text.splitlines(keepends=True),
                    op.content.splitlines(keepends=True),
                    fromfile=f"a/{op.path}",
                    tofile=f"b/{op.path}",
                )
            )
            diffs.append("".join(diff_lines))
            changed_files.append({"path": op.path, "operation": op.operation, "sha256": new_hash})

        return {
            "exec_workspace_id": exec_workspace_id,
            "changed_files": changed_files,
            "unified_diff": "\n".join(diffs),
        }

    def reconcile_patch_intent(
        self,
        exec_workspace_id: str,
        expected_post_hashes: dict[str, str],
    ) -> dict:
        """Inspect actual disk SHA-256 hashes after a crash to determine SUCCEEDED vs RECONCILIATION_REQUIRED."""
        ws = self.workspaces.get(exec_workspace_id)
        if not ws:
            return {"status": "RECONCILIATION_REQUIRED", "reason": "Execution workspace not found.", "mismatches": []}
        mismatches = []
        for rel_path, expected_sha in expected_post_hashes.items():
            try:
                target = self._validate_target_path(ws.workspace_root, rel_path)
            except ExecutionWorkspaceError:
                mismatches.append(rel_path)
                continue
            if not target.is_file() or _sha256_bytes(target.read_bytes()) != expected_sha:
                mismatches.append(rel_path)
        if mismatches:
            return {
                "status": "RECONCILIATION_REQUIRED",
                "reason": "Partial or unverified patch state detected on disk.",
                "mismatches": mismatches,
            }
        return {"status": "SUCCEEDED", "reason": "All expected post-patch hashes verified on disk.", "mismatches": []}

    def cleanup_workspace(self, exec_workspace_id: str) -> None:
        ws = self.workspaces.pop(exec_workspace_id, None)
        if not ws or not ws.owned_by_mercurivops:
            return
        if ws.mode == "git_worktree":
            git_exe = _safe_git_exe()
            if git_exe:
                subprocess.run(
                    [git_exe, "-C", ws.source_root, "worktree", "remove", "--force", ws.workspace_root],
                    capture_output=True,
                    check=False,
                )
        shutil.rmtree(ws.workspace_root, ignore_errors=True)
