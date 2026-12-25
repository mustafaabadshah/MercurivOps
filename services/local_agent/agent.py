from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import platform
import socket
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from foundation.plans import canonical, fingerprint
from foundation.v3.execution_workspace import (
    ExecutionWorkspace,
    ExecutionWorkspaceError,
    ExecutionWorkspaceManager,
    PatchOperation,
)
from foundation.v3.local_agent import LocalDirectorySandbox, LocalGrantError
from foundation.v3.local_mutation import MAX_BYTES, PatchIntent
from foundation.v3.project_context import ConnectedDevice, DirectoryGrant
from services.local_agent.env_inventory import collect_environment_inventory
from services.local_agent.terminal_exec import (
    CommandRequest,
    TerminalExecutionError,
    execute_governed_command,
)

AGENT_VERSION = "0.35.0"
DEFAULT_STATE_FILE = Path.home() / ".mercurivops" / "local-agent.json"
logger = logging.getLogger(__name__)


class LocalAgentClient:
    """Standalone read-only outbound Local Agent communicating with the MercurivOps control plane."""

    def __init__(
        self,
        *,
        api_url: str = "http://127.0.0.1:8100",
        state_file: str | Path | None = None,
        http_client: httpx.Client | None = None,
        allowed_roots: tuple[str | Path, ...] = (),
        allow_execution: bool = False,
        sandbox_image: str | None = None,
        allow_unsandboxed_commands: bool = False,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.state_file = Path(state_file) if state_file else DEFAULT_STATE_FILE
        self._client = http_client or httpx.Client(timeout=10.0)
        self.allowed_roots = frozenset(Path(root).resolve(strict=True) for root in allowed_roots)
        self.allow_execution = allow_execution
        self.sandbox_image = sandbox_image
        self.allow_unsandboxed_commands = allow_unsandboxed_commands
        self.sandbox = LocalDirectorySandbox()
        self.exec_manager = ExecutionWorkspaceManager(base_dir=self.state_file.parent / "exec_workspaces")
        self._ops_db_path = self.state_file.with_suffix(".ops.sqlite3")
        self.grant_capabilities: dict[str, set[str]] = {}
        self.grant_revisions: dict[str, int] = {}
        self.execution_workspace_grants: dict[str, str] = {}
        self.completed_ops: dict[str, dict[str, Any]] = self._load_completed_ops()
        self.state: dict[str, Any] = self._load_state()

    def _load_completed_ops(self) -> dict[str, dict[str, Any]]:
        try:
            self._ops_db_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(str(self._ops_db_path)) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS local_agent_ops (op_id TEXT PRIMARY KEY, result_json TEXT NOT NULL)")
                conn.execute("CREATE TABLE IF NOT EXISTS local_agent_intents (op_id TEXT PRIMARY KEY, intent_json TEXT NOT NULL)")
                conn.execute("CREATE TABLE IF NOT EXISTS local_agent_workspaces "
                             "(execution_id TEXT PRIMARY KEY, grant_id TEXT NOT NULL, data_json TEXT NOT NULL)")
                rows = conn.execute("SELECT op_id, result_json FROM local_agent_ops").fetchall()
                return {r[0]: json.loads(r[1]) for r in rows}
        except (OSError, sqlite3.Error, ValueError):
            return {}

    def _target_hashes(self, root: str, paths):
        observed = {}
        root_path = Path(root).resolve(strict=True)
        for path in paths:
            file_path = self.exec_manager._validate_target_path(root, path)
            if file_path != root_path / path:
                raise LocalGrantError("Patch target resolves through an alias.")
            if not file_path.exists():
                observed[path] = None
                continue
            if not file_path.is_file():
                raise LocalGrantError("Patch target is not a regular file.")
            with file_path.open("rb") as source:
                data = source.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise LocalGrantError("Patch preimage exceeds byte budget.")
            observed[path] = hashlib.sha256(data).hexdigest()
        return observed

    def record_pre_intent(self, op_id, intent) -> bool:
        with sqlite3.connect(str(self._ops_db_path)) as conn:
            row = conn.execute("INSERT OR IGNORE INTO local_agent_intents(op_id, intent_json) VALUES (?, ?)",
                               (op_id, json.dumps(intent)))
            return bool(row.rowcount)

    def read_pre_intent(self, op_id):
        with sqlite3.connect(str(self._ops_db_path)) as conn:
            row = conn.execute("SELECT intent_json FROM local_agent_intents WHERE op_id = ?", (op_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def reconcile_operation(self, op_id: str) -> dict[str, Any]:
        """Inspect disk hashes after an interrupted operation to detect partial vs complete writes."""
        if op_id in self.completed_ops:
            return self.completed_ops[op_id]
        intent = self.read_pre_intent(op_id)
        if not intent:
            return {"status": "RECONCILIATION_REQUIRED", "reason": "No recorded pre-operation intent found."}
        try:
            target = Path(intent["exec_workspace_root"]).resolve(strict=True)
            source_root = Path(intent["source_root"]).resolve(strict=True)
            if target.parent != self.exec_manager.base_dir.resolve() or source_root not in self.allowed_roots:
                raise LocalGrantError("Recorded roots are outside approved recovery scope.")
            actual = self._target_hashes(str(target), intent["expected_post_hashes"])
            source = self._target_hashes(str(source_root), intent["pre_hashes"])
        except (LocalGrantError, ExecutionWorkspaceError, KeyError, OSError, ValueError):
            return {"status": "RECONCILIATION_REQUIRED", "reason": "Recorded patch state could not be read safely."}
        result = {"operation_digest": intent["operation_digest"], "reconciled": True,
                  "verification": {"post_hashes": actual, "source_hashes": source, "pre_hashes": intent["pre_hashes"]}}
        if actual == intent["expected_post_hashes"] and source == intent["pre_hashes"]:
            return {"status": "SUCCEEDED", "result": result}
        if actual == intent["pre_hashes"] and source == intent["pre_hashes"]:
            return {"status": "FAILED", "reason": "Recovery verified no file changes. A new approval is required.", "result": result}
        return {"status": "RECONCILIATION_REQUIRED", "reason": "Observed partial or unexpected patch state.", "result": result}

    def _apply_approved_patch(self, op, payload, workspace_id, grant_id, kill_switch_state):
        try:
            intent = PatchIntent.model_validate(payload.get("intent"))
        except ValidationError:
            raise LocalGrantError("Canonical patch approval is required.") from None
        digest = intent.digest()
        if (not payload.get("approval_id") or payload.get("approval_digest") != digest or payload.get("digest") != digest
                or payload.get("approver_id") != intent.actor_id
                or (intent.operation_id, intent.device_id, intent.workspace_id, intent.grant_id, intent.deadline)
                != (op["id"], self.state.get("device_id"), workspace_id, grant_id, op.get("lease_expires_at"))
                or intent.grant_revision != self.grant_revisions.get(grant_id)
                or intent.deadline <= time.time() or kill_switch_state != "normal"):
            raise LocalGrantError("Patch approval, lease or workspace state is invalid.")
        grant = self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
        prior = self.read_pre_intent(op["id"])
        if prior:
            if prior.get("operation_digest") != digest:
                raise LocalGrantError("Operation identity is already bound to another intent.")
            return self.reconcile_operation(op["id"])
        ew = self._execution_workspace({"exec_workspace_id": intent.exec_workspace_id}, grant_id)
        if (ew.mode != "disposable_copy" or ew.source_root != grant.canonical_root
                or fingerprint(canonical(ew.base_hashes)) != intent.source_snapshot):
            raise LocalGrantError("Patch execution workspace snapshot changed.")
        expected_base = intent.base_hashes()
        expected_post = intent.post_hashes()
        if (self._target_hashes(ew.workspace_root, expected_base) != expected_base
                or self._target_hashes(ew.source_root, expected_base) != expected_base):
            raise LocalGrantError("Patch base or original file differs from the approved revision.")
        journal = {"exec_workspace_root": ew.workspace_root, "source_root": ew.source_root, "pre_hashes": expected_base,
                   "expected_post_hashes": expected_post, "operation_digest": digest}
        if not self.record_pre_intent(op["id"], journal):
            return self.reconcile_operation(op["id"])

        def verify_deadline():
            if intent.deadline <= time.time():
                raise ExecutionWorkspaceError("Patch deadline expired before the next write.")

        try:
            edits = [PatchOperation.model_validate(edit.model_dump()) for edit in intent.proposal.edits]
            patched = self.exec_manager.apply_patch(ew.exec_workspace_id, edits, max_files=intent.max_files,
                                                    max_bytes=intent.max_bytes, before_write=verify_deadline)
        except (ExecutionWorkspaceError, OSError):
            return self.reconcile_operation(op["id"])
        observed = self.reconcile_operation(op["id"])
        if observed["status"] == "SUCCEEDED":
            observed["result"].update(patched, reconciled=False)
        return observed

    def _save_completed_op(self, op_id: str, result: dict[str, Any]) -> None:
        self.completed_ops[op_id] = result
        try:
            with sqlite3.connect(str(self._ops_db_path)) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS local_agent_ops (op_id TEXT PRIMARY KEY, result_json TEXT NOT NULL)")
                conn.execute(
                    "INSERT OR REPLACE INTO local_agent_ops(op_id, result_json) VALUES (?, ?)",
                    (op_id, json.dumps(result)),
                )
                conn.commit()
        except (OSError, sqlite3.Error):
            pass

    def _load_state(self) -> dict[str, Any]:
        if self.state_file.exists():
            try:
                return json.loads(self.state_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}
        return {}

    def _save_state(self) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def enroll(
        self,
        *,
        workspace_id: str,
        enrollment_token: str,
        display_name: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "enrollment_token": enrollment_token.strip(),
            "display_name": display_name or socket.gethostname(),
            "os_family": platform.system().lower(),
            "arch": platform.machine(),
            "agent_version": AGENT_VERSION,
            "capabilities": ["list_files", "read_file", "snapshot", "env_inventory"],
        }
        resp = self._client.post(
            f"{self.api_url}/api/v1/workspaces/{workspace_id}/devices/enroll/complete",
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        self.state = {
            "workspace_id": workspace_id,
            "device_id": data["device_id"],
            "device_session_token": data["device_session_token"],
            "display_name": payload["display_name"],
        }
        self._save_state()
        return {"device_id": data["device_id"], "workspace_id": workspace_id, "status": data.get("status", "online")}

    def _auth_headers(self) -> dict[str, str]:
        tok = self.state.get("device_session_token", "")
        if not tok:
            raise LocalGrantError("Local Agent is not enrolled.")
        return {"Authorization": f"Bearer {tok}"}

    def _sync_grants(self, grants: list[dict[str, Any]], workspace_id: str, device_id: str) -> None:
        self.sandbox.enroll_device(
            ConnectedDevice(
                device_id=device_id,
                workspace_id=workspace_id,
                hostname=self.state.get("display_name", "local-device"),
                os_family=platform.system().lower(),
            )
        )
        self.sandbox.grants.clear()
        self.grant_capabilities.clear()
        self.grant_revisions.clear()
        for g in grants:
            if g.get("revoked"):
                continue
            try:
                root = Path(g["canonical_root"])
                if not root.is_absolute():
                    continue
                canonical_root = root.resolve(strict=True)
                if canonical_root not in self.allowed_roots:
                    continue
                self.sandbox.register_grant(
                    DirectoryGrant(
                        grant_id=g["id"],
                        workspace_id=workspace_id,
                        device_id=device_id,
                        canonical_root=str(canonical_root),
                        expires_at=float(g["expires_at"]),
                        revoked=bool(g.get("revoked", False)),
                        read_only=True,
                    )
                )
                local_capabilities = {"READ_PROJECT"}
                if self.allow_execution:
                    local_capabilities.update({"WRITE_EXECUTION_WORKSPACE", "EXECUTE_APPROVED_COMMANDS"})
                self.grant_capabilities[g["id"]] = local_capabilities.intersection(g.get("allowed_ops") or ["READ_PROJECT"])
                self.grant_revisions[g["id"]] = int(g.get("revision", 1))
            except (LocalGrantError, OSError, RuntimeError, TypeError, ValueError):
                continue

    def _execution_workspace(self, payload, grant_id):
        workspace_id = str(payload.get("exec_workspace_id", ""))
        ew = self.exec_manager.workspaces.get(workspace_id)
        if ew is None:
            with sqlite3.connect(str(self._ops_db_path)) as conn:
                row = conn.execute("SELECT data_json FROM local_agent_workspaces WHERE execution_id = ? AND grant_id = ?",
                                   (workspace_id, grant_id)).fetchone()
            if row:
                ew = ExecutionWorkspace.model_validate_json(row[0])
                target = Path(ew.workspace_root).resolve(strict=True)
                source = Path(ew.source_root).resolve(strict=True)
                if (ew.exec_workspace_id != workspace_id or target.parent != self.exec_manager.base_dir.resolve()
                        or target.name != workspace_id or source not in self.allowed_roots):
                    raise LocalGrantError("Recorded workspace is outside approved roots.")
                self.exec_manager.workspaces[workspace_id] = ew
                self.execution_workspace_grants[workspace_id] = grant_id
        if not ew or self.execution_workspace_grants.get(workspace_id) != grant_id:
            raise LocalGrantError("Execution workspace is outside the active directory grant.")
        return ew

    def _execute_operation(self, op: dict[str, Any], kill_switch_state: str, workspace_id: str) -> dict[str, Any]:
        op_id = op["id"]
        if op_id in self.completed_ops:
            return self.completed_ops[op_id]

        if kill_switch_state == "emergency_halt":
            res = {"status": "BLOCKED", "reason": "Emergency halt is active; local operation blocked."}
            self.completed_ops[op_id] = res
            return res

        if float(op.get("lease_expires_at", 0)) <= time.time():
            res = {"status": "EXPIRED", "reason": "Operation lease expired before local execution."}
            self.completed_ops[op_id] = res
            return res

        op_type = op.get("operation_type", "")
        payload = op.get("payload") or {}
        grant_id = op.get("grant_id") or ""

        try:
            if op_type in {"list_files", "read_file", "snapshot"} and "READ_PROJECT" not in self.grant_capabilities.get(
                grant_id, set(),
            ):
                raise LocalGrantError("Read requires a directory grant approved on this device.")
            if op_type == "env_inventory":
                data = collect_environment_inventory()
                res = {"status": "SUCCEEDED", "result": data}
            elif op_type == "list_files":
                files = self.sandbox.list_files(
                    grant_id=grant_id,
                    workspace_id=workspace_id,
                    kill_switch_state=kill_switch_state,
                    limit=int(payload.get("limit", 100)),
                )
                res = {"status": "SUCCEEDED", "result": {"files": files, "count": len(files)}}
            elif op_type == "read_file":
                file_data = self.sandbox.read_file(
                    grant_id=grant_id,
                    workspace_id=workspace_id,
                    relative_path=str(payload.get("path", "")),
                    kill_switch_state=kill_switch_state,
                )
                digest = hashlib.sha256(file_data["content"].encode("utf-8", errors="replace")).hexdigest()
                res = {"status": "SUCCEEDED", "result": {**file_data, "sha256": digest}}
            elif op_type == "snapshot":
                files = self.sandbox.list_files(
                    grant_id=grant_id,
                    workspace_id=workspace_id,
                    kill_switch_state=kill_switch_state,
                    limit=int(payload.get("limit", 30)),
                )
                docs = []
                for rel in files[:25]:
                    try:
                        fd = self.sandbox.read_file(
                            grant_id=grant_id,
                            workspace_id=workspace_id,
                            relative_path=rel,
                            kill_switch_state=kill_switch_state,
                        )
                        docs.append({
                            "path": rel,
                            "blob": hashlib.sha256(fd["content"].encode("utf-8", errors="replace")).hexdigest()[:16],
                            "text": fd["content"][:16384],
                        })
                    except LocalGrantError:
                        continue
                res = {"status": "SUCCEEDED", "result": {"files_count": len(files), "snapshot": docs}}
            elif op_type == "create_exec_workspace":
                caps = self.grant_capabilities.get(grant_id, set())
                if "WRITE_EXECUTION_WORKSPACE" not in caps:
                    raise LocalGrantError("Grant lacks WRITE_EXECUTION_WORKSPACE capability.")
                grant_obj = self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
                ew = self.exec_manager.create_workspace(grant_obj.canonical_root, prefer_worktree=bool(payload.get("prefer_worktree", True)))
                with sqlite3.connect(str(self._ops_db_path)) as conn:
                    conn.execute("INSERT INTO local_agent_workspaces(execution_id, grant_id, data_json) VALUES (?, ?, ?)",
                                 (ew.exec_workspace_id, grant_id, ew.model_dump_json(exclude={"base_contents"})))
                self.execution_workspace_grants[ew.exec_workspace_id] = grant_id
                res = {"status": "SUCCEEDED", "result": {
                    "exec_workspace_id": ew.exec_workspace_id, "mode": ew.mode, "workspace_root": ew.workspace_root,
                    "source_snapshot": fingerprint(canonical(ew.base_hashes)),
                }}
            elif op_type == "apply_patch":
                caps = self.grant_capabilities.get(grant_id, set())
                if "WRITE_EXECUTION_WORKSPACE" not in caps:
                    raise LocalGrantError("Grant lacks WRITE_EXECUTION_WORKSPACE capability.")
                res = self._apply_approved_patch(op, payload, workspace_id, grant_id, kill_switch_state)
            elif op_type == "run_command":
                caps = self.grant_capabilities.get(grant_id, set())
                if "EXECUTE_APPROVED_COMMANDS" not in caps:
                    raise LocalGrantError("Grant lacks EXECUTE_APPROVED_COMMANDS capability.")
                self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
                ew = self._execution_workspace(payload, grant_id)
                if not self.sandbox_image and not self.allow_unsandboxed_commands:
                    raise LocalGrantError("No command sandbox is configured on this device.")
                cmd_res = execute_governed_command(
                    CommandRequest(
                        executable=str(payload.get("executable", "")),
                        args=[str(a) for a in payload.get("args", [])],
                        cwd=ew.workspace_root,
                        timeout_seconds=int(payload.get("timeout_seconds", 30)),
                        max_output_bytes=int(payload.get("max_output_bytes", 32768)),
                    ),
                    allowed_root=ew.workspace_root,
                    sandbox_image=self.sandbox_image,
                )
                cmd_res["execution_workspace_id"] = ew.exec_workspace_id
                res = {"status": "SUCCEEDED" if cmd_res["exit_code"] == 0 else "FAILED", "result": cmd_res}
            elif op_type == "container_op":
                caps = self.grant_capabilities.get(grant_id, set())
                if "EXECUTE_APPROVED_COMMANDS" not in caps:
                    raise LocalGrantError("Container execution requires EXECUTE_APPROVED_COMMANDS capability on this device.")
                grant_obj = self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
                from foundation.v3.container_engineering import (
                    ContainerExecutionEngine,
                    LiveContainerCliAdapter,
                    verify_build_context_tree,
                )
                ctx_manifest = verify_build_context_tree(grant_obj.canonical_root, str(payload.get("context_path", ".")))
                runtime_kind = "podman" if payload.get("runtime_kind") == "podman" else "docker"
                runner = getattr(self, "container_adapter", None) or LiveContainerCliAdapter(runtime_kind=runtime_kind)
                eng = ContainerExecutionEngine(runner)
                if payload.get("action") == "inspect_runtime":
                    res = {"status": "SUCCEEDED", "result": {"runtime": eng.inspect_runtime().model_dump(), "context_manifest": ctx_manifest}}
                else:
                    out = runner.build_image(
                        context_path=str(Path(grant_obj.canonical_root) / str(payload.get("context_path", "."))),
                        dockerfile_path=str(payload.get("dockerfile_path", "Dockerfile")),
                        image_tag=str(payload.get("image_tag", "mercurivops/local:latest")),
                        build_args=dict(payload.get("build_args", {})),
                    )
                    res = {"status": "SUCCEEDED", "result": {**out, "context_manifest": ctx_manifest, "executed_on_device": self.state.get("device_id")}}
            elif op_type == "tool_install":
                caps = self.grant_capabilities.get(grant_id, set())
                if "EXECUTE_APPROVED_COMMANDS" not in caps:
                    raise LocalGrantError("Tool installation requires EXECUTE_APPROVED_COMMANDS capability on this device.")
                self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
                from foundation.v3.tool_installation import PortableToolInstallerAdapter, StatefulToolInstallHarness
                tools_root = Path(str(payload.get("tools_root") or (self.state_file.parent / "tools")))
                adapter = getattr(self, "tool_adapter", None) or PortableToolInstallerAdapter(tools_root=tools_root)
                tool_id = str(payload.get("tool_id", ""))
                exact_ver = str(payload.get("exact_version", ""))
                expected_sha = str(payload.get("expected_sha256", ""))
                if isinstance(adapter, StatefulToolInstallHarness):
                    from foundation.v3.tool_installation import prepare_tool_install_proposal
                    prop = prepare_tool_install_proposal(
                        proposal_id=op_id, workspace_id=workspace_id, project_id=str(payload.get("project_id", "default")),
                        device_id=str(self.state.get("device_id", "")), tool_id=tool_id, exact_version=exact_ver,
                        strategy="PORTABLE_BINARY", destination_dir=str(tools_root / tool_id / exact_ver),
                        expected_sha256=expected_sha, allow_insecure_test_transport=True,
                    )
                    out = adapter.execute_proposal(prop)
                else:
                    archive_bytes = bytes.fromhex(str(payload.get("archive_hex", "")))
                    out = adapter.install_from_archive(
                        tool_id=tool_id, exact_version=exact_ver, archive_bytes=archive_bytes,
                        expected_sha256=expected_sha, executable_rel_path=str(payload.get("executable_rel_path", f"{tool_id}.py")),
                        version_probe_args=["--version"],
                    )
                res = {"status": "SUCCEEDED", "result": {**out, "executed_on_device": self.state.get("device_id")}}
            elif op_type == "ssh_private_op":
                caps = self.grant_capabilities.get(grant_id, set())
                if "EXECUTE_APPROVED_COMMANDS" not in caps:
                    raise LocalGrantError("Private SSH routing requires EXECUTE_APPROVED_COMMANDS capability on this device.")
                self.sandbox._validate_grant(grant_id, workspace_id, kill_switch_state)
                from foundation.v3.ssh_engineering import LiveOpenSSHAdapter, SshHostIdentity
                ssh_adapter = getattr(self, "ssh_adapter", None) or LiveOpenSSHAdapter(allow_private_via_local_agent=True)
                host_id = SshHostIdentity.model_validate(payload["host_identity"])
                out = ssh_adapter.run_typed_operation(
                    host_identity=host_id,
                    username=str(payload["username"]),
                    operation_id=str(payload["ssh_operation_id"]),
                    args=dict(payload.get("args", {})),
                    key_path=payload.get("key_path"),
                    known_hosts_dir=self.state_file.parent / "known_hosts",
                )
                res = {"status": "SUCCEEDED" if out.get("exit_code", 1) == 0 else "FAILED", "result": {**out, "executed_on_device": self.state.get("device_id")}}
            else:
                res = {"status": "BLOCKED", "reason": f"Unsupported operation: {op_type}"}
        except (LocalGrantError, ExecutionWorkspaceError, TerminalExecutionError, OSError, sqlite3.Error, ValidationError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            reason = ("Command rejected by the Local Agent." if op_type == "run_command"
                      else f"Malformed operation payload ({type(exc).__name__})." if isinstance(exc, (KeyError, TypeError))
                      else str(exc))
            res = {"status": "BLOCKED", "reason": reason}

        self._save_completed_op(op_id, res)
        return res

    def poll_once(self, *, include_env: bool = True) -> dict[str, Any]:
        device_id = self.state.get("device_id")
        workspace_id = self.state.get("workspace_id")
        if not device_id or not workspace_id:
            raise LocalGrantError("Local Agent is not enrolled.")

        hb_payload = {
            "environment": collect_environment_inventory() if include_env else None,
        }
        resp = self._client.post(
            f"{self.api_url}/api/v1/devices/{device_id}/heartbeat",
            headers=self._auth_headers(),
            json=hb_payload,
        )
        resp.raise_for_status()
        body = resp.json()
        ks = body.get("kill_switch_state", "normal")
        self._sync_grants(body.get("grants", []), workspace_id, device_id)

        processed = []
        for op in body.get("queued_operations", []):
            outcome = self._execute_operation(op, ks, workspace_id)
            post_res = self._client.post(
                f"{self.api_url}/api/v1/devices/{device_id}/operations/{op['id']}/result",
                headers=self._auth_headers(),
                json=outcome,
            )
            post_res.raise_for_status()
            processed.append({"operation_id": op["id"], "status": outcome["status"]})
        for op_id in body.get("recover_patch_operations", []):
            outcome = self.reconcile_operation(op_id)
            post_res = self._client.post(
                f"{self.api_url}/api/v1/devices/{device_id}/operations/{op_id}/result",
                headers=self._auth_headers(), json=outcome,
            )
            post_res.raise_for_status()
            processed.append({"operation_id": op_id, "status": outcome["status"]})

        return {"device_id": device_id, "kill_switch_state": ks, "processed": processed}

    def run_loop(self, *, max_polls: int = 0, interval_s: float = 1.0) -> None:
        polls = failures = 0
        reported_env = False
        while max_polls <= 0 or polls < max_polls:
            try:
                self.poll_once(include_env=not reported_env)
                reported_env, failures = True, 0
            except httpx.HTTPError as exc:
                # A rejected credential will not fix itself; outages and 5xx will.
                if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500 \
                        and exc.response.status_code != 429:
                    raise
                failures += 1
                logger.warning("Control plane unreachable (%s); retrying.", type(exc).__name__)
            polls += 1
            if max_polls <= 0 or polls < max_polls:
                time.sleep(min(interval_s * 2 ** min(failures, 6), 60.0))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MercurivOps Local Agent Worker")
    parser.add_argument("--api-url", default=os.getenv("MERCURIVOPS_API_URL", "http://127.0.0.1:8100"))
    parser.add_argument("--state-file", default=str(DEFAULT_STATE_FILE))
    parser.add_argument("--max-polls", type=int, default=0)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--allow-root", action="append", default=[], help="Locally approved directory (repeatable).")
    parser.add_argument("--allow-execution", action="store_true", help="Permit execution capabilities on approved roots.")
    parser.add_argument("--sandbox-image", default=os.getenv("MERCURIVOPS_SANDBOX_IMAGE"),
                        help="Local Docker image that approved commands run in, without network access.")
    parser.add_argument("--unsandboxed-commands", action="store_true",
                        help="Run approved commands directly on this machine with your own rights.")
    args = parser.parse_args(argv)
    client = LocalAgentClient(
        api_url=args.api_url, state_file=args.state_file,
        allowed_roots=tuple(args.allow_root), allow_execution=args.allow_execution,
        sandbox_image=args.sandbox_image, allow_unsandboxed_commands=args.unsandboxed_commands,
    )
    client.run_loop(max_polls=args.max_polls, interval_s=args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
