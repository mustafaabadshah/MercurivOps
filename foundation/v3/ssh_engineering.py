"""Governed SSH host-key verification, OpenSSH adapter, remote engineering operations, and reconciliation (M55)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.github_engineering import redact_ci_logs

_SAFE_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,252}$")
_SAFE_USER_RE = re.compile(r"^[a-z_][a-z0-9_\-]{0,31}$")
_SAFE_SERVICE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-@]{0,80}$")
_SHELL_META_RE = re.compile(r"[;|&$`><\n\r]")
_SSH_SECRET_RE = re.compile(
    r"(?:-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----|SSH_PASSPHRASE\s*=\s*\S+|Authorization:\s*(?:Bearer|Basic)\s+\S+)",
    re.IGNORECASE | re.DOTALL,
)
_BLOCKED_REMOTE_PATHS = ("/.ssh/", "/etc/shadow", "/etc/sudoers", "/etc/passwd", "/root/.ssh")


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def redact_ssh_output(raw_text: str, *, max_bytes: int = 8192) -> tuple[str, int, bool]:
    extra = 0

    def _sub(_m: re.Match[str]) -> str:
        nonlocal extra
        extra += 1
        return "[REDACTED]"

    pre_cleaned = _SSH_SECRET_RE.sub(_sub, raw_text)
    cleaned, count, truncated = redact_ci_logs(pre_cleaned, max_bytes=max_bytes)
    return cleaned, count + extra, truncated


def validate_ssh_destination(
    host: str,
    port: int = 22,
    *,
    route: Literal["DIRECT_BACKEND", "LOCAL_AGENT"] = "DIRECT_BACKEND",
    allow_insecure_test_transport: bool = False,
) -> tuple[str, int]:
    cleaned = host.strip().lower()
    if not cleaned or not _SAFE_HOST_RE.match(cleaned):
        raise ValueError(f"Invalid SSH hostname '{host}'.")
    if port < 1 or port > 65535:
        raise ValueError(f"Invalid SSH port {port}.")
    if route == "DIRECT_BACKEND" and not allow_insecure_test_transport:
        if cleaned in {"localhost", "metadata.google.internal"} or cleaned.endswith(".local"):
            raise ValueError(f"Direct backend SSH blocked for internal host '{cleaned}'; use enrolled Local Agent route.")
        try:
            ip = ipaddress.ip_address(cleaned)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Direct backend SSH blocked for private/loopback IP '{cleaned}'; use enrolled Local Agent route.")
        except ValueError as exc:
            if "Direct backend SSH blocked" in str(exc):
                raise
    return cleaned, port


def validate_remote_path(authorized_root: str, target_path: str) -> str:
    root_norm = authorized_root.strip().rstrip("/") or "/"
    if not root_norm.startswith("/"):
        raise ValueError("Authorized remote root must be an absolute POSIX path.")
    raw = target_path.strip()
    if not raw or "\x00" in raw or _SHELL_META_RE.search(raw):
        raise ValueError(f"Unsafe remote path rejected: '{target_path}'.")
    joined = PurePosixPath(raw) if raw.startswith("/") else PurePosixPath(root_norm) / raw
    if ".." in joined.parts:
        raise ValueError(f"Remote path traversal rejected: '{target_path}'.")
    norm = str(joined)
    if norm != root_norm and not norm.startswith(root_norm.rstrip("/") + "/"):
        raise ValueError(f"Remote path '{norm}' escapes authorized root '{root_norm}'.")
    low = norm.lower()
    if any(b in low for b in _BLOCKED_REMOTE_PATHS):
        raise ValueError(f"Access to protected remote path '{norm}' is blocked.")
    return norm


class SshHostIdentity(BaseModel):
    host: str
    port: int = 22
    algorithm: Literal["ssh-ed25519", "ecdsa-sha2-nistp256", "rsa-sha2-512"] = "ssh-ed25519"
    fingerprint_sha256: str
    public_key_line: str = ""


def verify_pinned_host_key(*, pinned: SshHostIdentity, presented: SshHostIdentity) -> tuple[bool, str]:
    """Strict host-key verification; never auto-accepts unknown or changed keys."""
    if pinned.host.lower() != presented.host.lower() or pinned.port != presented.port:
        return False, f"Host identity endpoint mismatch: expected {pinned.host}:{pinned.port}, got {presented.host}:{presented.port}."
    if pinned.algorithm != presented.algorithm:
        return False, f"SSH host-key algorithm mismatch: expected {pinned.algorithm}, got {presented.algorithm}."
    if not hmac.compare_digest(pinned.fingerprint_sha256.encode("utf-8"), presented.fingerprint_sha256.encode("utf-8")):
        return False, "SSH host key CHANGED or unrecognized; connection blocked pending trusted re-enrollment."
    return True, "host_key_verified"


def build_typed_remote_command(
    *,
    operation_id: str,
    authorized_root: str,
    args: dict[str, Any] | None = None,
) -> str:
    """Construct a strict typed remote command; rejects arbitrary shell commands and metacharacters."""
    params = args or {}
    for k, v in params.items():
        if k != "content" and isinstance(v, str) and _SHELL_META_RE.search(v):
            raise ValueError(f"Shell metacharacter rejected in argument '{k}'.")
    if operation_id == "ssh.connection.verify":
        return "uname -sm && id -un"
    if operation_id == "ssh.environment.discover":
        return "uname -srm && command -v git python3 node docker || true"
    if operation_id == "ssh.project.inspect":
        root_q = shlex.quote(validate_remote_path(authorized_root, authorized_root))
        return f"git -C {root_q} rev-parse --short HEAD && git -C {root_q} status --short"
    if operation_id == "ssh.file.read":
        fpath = validate_remote_path(authorized_root, str(params.get("path", "")))
        return f"head -c 8192 {shlex.quote(fpath)}"
    if operation_id == "ssh.service.inspect":
        svc = str(params.get("service_name", ""))
        if not _SAFE_SERVICE_RE.match(svc):
            raise ValueError(f"Unsafe service name '{svc}'.")
        return f"systemctl is-active {shlex.quote(svc)} && journalctl -u {shlex.quote(svc)} -n 20 --no-pager"
    if operation_id == "ssh.file.write":
        fpath = validate_remote_path(authorized_root, str(params.get("path", "")))
        b64 = base64.b64encode(str(params.get("content", "")).encode("utf-8")).decode("ascii")
        return f"printf %s {shlex.quote(b64)} | base64 -d > {shlex.quote(fpath)}"
    raise ValueError(f"Unsupported or prohibited remote SSH operation '{operation_id}'.")


class SshConnectionConfig(BaseModel):
    connection_id: str
    workspace_id: str
    owner_id: str
    host: str
    port: int = 22
    username: str
    auth_method: Literal["private_key_brokered", "device_local_key", "password_brokered"] = "private_key_brokered"
    route: Literal["DIRECT_BACKEND", "LOCAL_AGENT"] = "DIRECT_BACKEND"
    device_id: str | None = None
    authorized_root: str = "/srv/app"
    host_identity: SshHostIdentity
    host_verified: bool = True
    revoked: bool = False


class SshOperationProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    connection_id: str
    host: str
    port: int
    username: str
    host_fingerprint: str
    route: Literal["DIRECT_BACKEND", "LOCAL_AGENT"]
    device_id: str | None = None
    authorized_root: str
    operation_id: str
    args: dict[str, Any] = Field(default_factory=dict)
    expected_base_sha256: str | None = None
    digest: str
    summary: str


class SshApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class SshOperationVerification(BaseModel):
    operation_id: str
    connection_id: str
    host: str
    ssh_operation_id: str
    state: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED", "BLOCKED"]
    verified: bool
    exit_code: int | None = None
    output_excerpt: str = ""
    redacted_count: int = 0
    verified_sha256: str | None = None
    evidence_summary: str


class LiveOpenSSHAdapter:
    """Production OpenSSH CLI adapter enforcing StrictHostKeyChecking=yes and no forwarding."""

    def __init__(self, *, allow_private_via_local_agent: bool = False, runner=None, timeout: float = 20.0):
        self.allow_private_via_local_agent = allow_private_via_local_agent
        self.runner = runner
        self.timeout = timeout

    def build_ssh_argv(
        self,
        *,
        host_identity: SshHostIdentity,
        username: str,
        remote_command: str,
        known_hosts_file: Path,
        key_path: str | None = None,
    ) -> list[str]:
        if not _SAFE_USER_RE.match(username):
            raise ValueError(f"Unsafe SSH username '{username}'.")
        null_cfg = "NUL" if os.name == "nt" else "/dev/null"
        argv = [
            "ssh",
            "-F", null_cfg,
            "-p", str(host_identity.port),
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={known_hosts_file}",
            "-o", "BatchMode=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "ForwardAgent=no",
            "-o", "ForwardX11=no",
            "-o", "PermitLocalCommand=no",
            "-o", "ClearAllForwardings=yes",
            "-o", "ConnectTimeout=10",
        ]
        if key_path:
            argv.extend(["-i", key_path])
        argv.append(f"{username}@{host_identity.host}")
        argv.append(remote_command)
        return argv

    def run_typed_operation(
        self,
        *,
        host_identity: SshHostIdentity,
        username: str,
        operation_id: str,
        authorized_root: str = "/srv/app",
        args: dict[str, Any] | None = None,
        key_path: str | None = None,
        known_hosts_dir: Path | None = None,
    ) -> dict[str, Any]:
        route = "LOCAL_AGENT" if self.allow_private_via_local_agent else "DIRECT_BACKEND"
        validate_ssh_destination(host_identity.host, host_identity.port, route=route)
        remote_cmd = build_typed_remote_command(operation_id=operation_id, authorized_root=authorized_root, args=args)
        kh_dir = known_hosts_dir or (Path.cwd() / ".mercurivops_kh")
        kh_dir.mkdir(parents=True, exist_ok=True)
        kh_file = kh_dir / f"{host_identity.host}_{host_identity.port}.known_hosts"
        if host_identity.public_key_line:
            kh_entry = f"[{host_identity.host}]:{host_identity.port} {host_identity.public_key_line}\n"
            kh_file.write_text(kh_entry, encoding="utf-8")
        argv = self.build_ssh_argv(
            host_identity=host_identity,
            username=username,
            remote_command=remote_cmd,
            known_hosts_file=kh_file,
            key_path=key_path,
        )
        if self.runner is not None:
            return self.runner(argv)
        exe = shutil.which("ssh")
        if not exe:
            raise RuntimeError("OpenSSH 'ssh' client is not installed on this host.")
        proc = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=self.timeout, check=False)
        cleaned, redacted, _ = redact_ssh_output((proc.stdout or "") + (proc.stderr or ""))
        return {"exit_code": proc.returncode, "output": cleaned, "redacted_count": redacted}


class StatefulSshHarness:
    """Explicitly injected controlled SSH remote server harness for deterministic verification."""

    def __init__(
        self,
        *,
        host: str = "10.24.0.15",
        port: int = 22,
        username: str = "deploy",
        authorized_root: str = "/srv/app",
    ):
        self.host = host
        self.port = port
        self.username = username
        self.authorized_root = authorized_root
        self.host_identity = SshHostIdentity(
            host=host,
            port=port,
            algorithm="ssh-ed25519",
            fingerprint_sha256="SHA256:m55ControlledHostKeyEd25519Fingerprint",
            public_key_line="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIM55TestKey",
        )
        self.revoked = False
        self.fail_next_op = False
        self.drop_next_response = False
        self.files: dict[str, str] = {
            f"{authorized_root}/README.md": "# Remote App\n",
            f"{authorized_root}/config.yaml": "port: 8000\nenv: staging\n",
        }
        self.services: dict[str, dict[str, str]] = {
            "mercurivops-api.service": {
                "state": "active",
                "logs": (
                    "systemd[1]: Started mercurivops-api.service.\n"
                    "SSH_PASSPHRASE=super-secret-passphrase-leaked\n"
                    "INFO: Listening on 127.0.0.1:8000\n"
                ),
            }
        }
        self.exec_count = 0

    def execute_typed(
        self,
        *,
        pinned_identity: SshHostIdentity,
        operation_id: str,
        authorized_root: str,
        args: dict[str, Any] | None = None,
        expected_base_sha256: str | None = None,
    ) -> dict[str, Any]:
        if self.revoked:
            raise PermissionError("SSH connection or grant is revoked.")
        ok, msg = verify_pinned_host_key(pinned=pinned_identity, presented=self.host_identity)
        if not ok:
            raise PermissionError(msg)
        # Validate typed command safety just like production
        _ = build_typed_remote_command(operation_id=operation_id, authorized_root=authorized_root, args=args)
        if self.fail_next_op:
            self.fail_next_op = False
            raise RuntimeError(f"Simulated SSH transport error on '{operation_id}'.")

        params = args or {}
        if operation_id == "ssh.connection.verify":
            out = f"Linux 6.8.0-x86_64\n{self.username}\n"
            return {"exit_code": 0, "output": out, "verified_sha256": None}
        if operation_id == "ssh.environment.discover":
            return {
                "exit_code": 0,
                "output": "os=linux arch=x86_64 ram_mb=4096 disk_free_gb=24.5 tools=git,python3,docker",
                "environment": {
                    "os": "linux",
                    "arch": "x86_64",
                    "ram_mb": 4096,
                    "disk_free_gb": 24.5,
                    "tools": ["git", "python3", "docker"],
                },
            }
        if operation_id == "ssh.project.inspect":
            return {"exit_code": 0, "output": "commit=a1b2c3d branch=main dirty=false", "commit": "a1b2c3d", "branch": "main"}
        if operation_id == "ssh.file.read":
            fpath = validate_remote_path(authorized_root, str(params.get("path", "")))
            if fpath not in self.files:
                raise KeyError(f"Remote file '{fpath}' not found.")
            content = self.files[fpath]
            return {
                "exit_code": 0,
                "output": content,
                "verified_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
        if operation_id == "ssh.service.inspect":
            svc = str(params.get("service_name", "mercurivops-api.service"))
            info = self.services.get(svc)
            if not info:
                raise KeyError(f"Service '{svc}' not found.")
            return {"exit_code": 0, "output": f"state={info['state']}\n{info['logs']}", "service_state": info["state"]}
        if operation_id == "ssh.file.write":
            fpath = validate_remote_path(authorized_root, str(params.get("path", "")))
            if expected_base_sha256 is not None:
                cur = self.files.get(fpath, "")
                cur_sha = hashlib.sha256(cur.encode("utf-8")).hexdigest() if fpath in self.files else None
                if cur_sha != expected_base_sha256:
                    raise ValueError(f"Remote source drift detected for '{fpath}'.")
            new_content = str(params.get("content", ""))
            self.files[fpath] = new_content
            new_sha = hashlib.sha256(new_content.encode("utf-8")).hexdigest()
            self.exec_count += 1
            if self.drop_next_response:
                self.drop_next_response = False
                raise RuntimeError("RECONCILIATION_REQUIRED: SSH channel dropped after remote write.")
            return {"exit_code": 0, "output": f"wrote {len(new_content)} bytes", "verified_sha256": new_sha}
        raise ValueError(f"Unsupported SSH operation '{operation_id}'.")


def prepare_ssh_operation_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    conn: SshConnectionConfig,
    operation_id: str,
    args: dict[str, Any] | None = None,
    expected_base_sha256: str | None = None,
) -> SshOperationProposal:
    clean_args = dict(args or {})
    # Validate command safety and path containment up-front
    _ = build_typed_remote_command(operation_id=operation_id, authorized_root=conn.authorized_root, args=clean_args)
    payload = {
        "connection_id": conn.connection_id,
        "host": conn.host,
        "port": conn.port,
        "username": conn.username,
        "host_fingerprint": conn.host_identity.fingerprint_sha256,
        "route": conn.route,
        "device_id": conn.device_id,
        "authorized_root": conn.authorized_root,
        "operation_id": operation_id,
        "args": clean_args,
        "expected_base_sha256": expected_base_sha256,
    }
    return SshOperationProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        connection_id=conn.connection_id,
        host=conn.host,
        port=conn.port,
        username=conn.username,
        host_fingerprint=conn.host_identity.fingerprint_sha256,
        route=conn.route,
        device_id=conn.device_id,
        authorized_root=conn.authorized_root,
        operation_id=operation_id,
        args=clean_args,
        expected_base_sha256=expected_base_sha256,
        digest=_stable_digest(payload),
        summary=f"Run {operation_id} on {conn.username}@{conn.host}:{conn.port} ({conn.route})",
    )


def issue_ssh_approval(
    *,
    proposal: SshOperationProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> SshApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("SSH operation approval blocked in read_only autonomy mode.")
    res = policy.evaluate(
        action="github.workflow_dispatch",
        actor_role=approver_role,
        plan_approved=True,
        digest_matches=True,
        kill_switch_state=kill_switch_state,
    )
    if not res.allowed:
        raise PermissionError(res.reason)
    if approver_role.lower() not in {"owner", "admin", "operator"}:
        raise PermissionError(f"Role '{approver_role}' cannot approve SSH operations.")
    return SshApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"ssh_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


class SshExecutionEngine:
    """Governed SSH execution engine with host-key pinning, redaction, verification, and reconciliation."""

    def __init__(self, backend: StatefulSshHarness | LiveOpenSSHAdapter):
        self.backend = backend
        self.receipts: dict[str, SshOperationVerification] = {}

    def run_read_operation(
        self,
        *,
        conn: SshConnectionConfig,
        operation_id: str,
        args: dict[str, Any] | None = None,
        kill_switch_state: str = "normal",
    ) -> dict[str, Any]:
        if kill_switch_state == "emergency_halt":
            raise PermissionError("SSH read blocked by emergency_halt.")
        if conn.revoked or not conn.host_verified:
            raise PermissionError("SSH connection is revoked or host key is unverified.")
        if isinstance(self.backend, StatefulSshHarness):
            res = self.backend.execute_typed(
                pinned_identity=conn.host_identity,
                operation_id=operation_id,
                authorized_root=conn.authorized_root,
                args=args,
            )
            cleaned, red_count, _ = redact_ssh_output(str(res.get("output", "")))
            res["output"] = cleaned
            res["redacted_count"] = red_count
            return res
        return self.backend.run_typed_operation(
            host_identity=conn.host_identity,
            username=conn.username,
            operation_id=operation_id,
            authorized_root=conn.authorized_root,
            args=args,
        )

    def execute_proposal(
        self,
        *,
        conn: SshConnectionConfig,
        proposal: SshOperationProposal,
        approval: SshApprovalEnvelope,
        operation_id: str,
        brokered_secret: str | None = None,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
    ) -> SshOperationVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"SSH execution blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("SSH execution blocked in read_only autonomy mode.")
        if conn.revoked or not conn.host_verified:
            raise PermissionError("SSH connection is revoked or host identity is unverified.")
        if conn.host_identity.fingerprint_sha256 != proposal.host_fingerprint:
            raise PermissionError("SSH host-key fingerprint drifted from approved proposal.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the SSH operation proposal digest.")
        if conn.auth_method == "private_key_brokered" and not brokered_secret:
            raise PermissionError("Brokered SSH private key is required before execution.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]

        if not isinstance(self.backend, StatefulSshHarness):
            res = self.backend.run_typed_operation(
                host_identity=conn.host_identity,
                username=conn.username,
                operation_id=proposal.operation_id,
                authorized_root=conn.authorized_root,
                args=proposal.args,
            )
        else:
            res = self.backend.execute_typed(
                pinned_identity=conn.host_identity,
                operation_id=proposal.operation_id,
                authorized_root=conn.authorized_root,
                args=proposal.args,
                expected_base_sha256=proposal.expected_base_sha256,
            )

        cleaned, red_count, _ = redact_ssh_output(str(res.get("output", "")))
        verified_sha = res.get("verified_sha256")
        if proposal.operation_id == "ssh.file.write" and isinstance(self.backend, StatefulSshHarness):
            readback = self.backend.execute_typed(
                pinned_identity=conn.host_identity,
                operation_id="ssh.file.read",
                authorized_root=conn.authorized_root,
                args={"path": proposal.args.get("path", "")},
            )
            verified_sha = readback.get("verified_sha256")

        ver = SshOperationVerification(
            operation_id=operation_id,
            connection_id=conn.connection_id,
            host=conn.host,
            ssh_operation_id=proposal.operation_id,
            state="SUCCEEDED" if res.get("exit_code", 1) == 0 else "FAILED",
            verified=res.get("exit_code", 1) == 0,
            exit_code=int(res.get("exit_code", 0)),
            output_excerpt=cleaned,
            redacted_count=red_count,
            verified_sha256=verified_sha,
            evidence_summary=f"Executed {proposal.operation_id} on {conn.host} (exit={res.get('exit_code', 0)})",
        )
        self.receipts[operation_id] = ver
        return ver

    def reconcile_remote_operation(
        self,
        *,
        conn: SshConnectionConfig,
        proposal: SshOperationProposal,
        operation_id: str,
    ) -> SshOperationVerification:
        if proposal.operation_id == "ssh.file.write" and isinstance(self.backend, StatefulSshHarness):
            try:
                rb = self.backend.execute_typed(
                    pinned_identity=conn.host_identity,
                    operation_id="ssh.file.read",
                    authorized_root=conn.authorized_root,
                    args={"path": proposal.args.get("path", "")},
                )
                expected_new = hashlib.sha256(str(proposal.args.get("content", "")).encode("utf-8")).hexdigest()
                if rb.get("verified_sha256") == expected_new:
                    ver = SshOperationVerification(
                        operation_id=operation_id,
                        connection_id=conn.connection_id,
                        host=conn.host,
                        ssh_operation_id=proposal.operation_id,
                        state="SUCCEEDED",
                        verified=True,
                        verified_sha256=expected_new,
                        evidence_summary=f"Reconciled remote write at {proposal.args.get('path')} via read-back SHA-256.",
                    )
                    self.receipts[operation_id] = ver
                    return ver
            except Exception:
                pass
        return SshOperationVerification(
            operation_id=operation_id,
            connection_id=conn.connection_id,
            host=conn.host,
            ssh_operation_id=proposal.operation_id,
            state="RECONCILIATION_REQUIRED",
            verified=False,
            evidence_summary=f"Remote state for '{proposal.operation_id}' on {conn.host} could not be confirmed.",
        )
