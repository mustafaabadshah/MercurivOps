"""Governed Ansible inventory security, playbook audit, adapter, and verification (M56)."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.ssh_engineering import SshHostIdentity, validate_remote_path, verify_pinned_host_key

SAFE_ANSIBLE_MODULES = frozenset({
    "ansible.builtin.copy",
    "ansible.builtin.file",
    "ansible.builtin.lineinfile",
    "ansible.builtin.template",
    "copy",
    "file",
    "lineinfile",
    "template",
})

UNSAFE_ANSIBLE_MODULES = frozenset({
    "shell",
    "ansible.builtin.shell",
    "command",
    "ansible.builtin.command",
    "raw",
    "ansible.builtin.raw",
    "script",
    "ansible.builtin.script",
    "expect",
    "ansible.builtin.expect",
})


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


class AnsibleAuditFinding(BaseModel):
    rule_id: str
    severity: Literal["HIGH", "MEDIUM", "LOW"]
    blocking: bool = False
    message: str


class AnsibleExecutionProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    target_hosts: list[str]
    host_fingerprints: dict[str, str]
    playbook_digest: str
    inventory_digest: str
    authorized_root: str
    check_mode_preview: str = ""
    digest: str
    summary: str


class AnsibleApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class AnsibleExecutionVerification(BaseModel):
    operation_id: str
    state: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED", "BLOCKED"]
    verified: bool
    per_host_results: dict[str, dict[str, Any]] = Field(default_factory=dict)
    evidence_summary: str


def validate_ansible_inventory(
    *,
    inventory_hosts: list[str],
    authorized_ssh_identities: dict[str, SshHostIdentity],
) -> list[str]:
    """Verify every Ansible target host is explicitly authorized and host-key pinned."""
    if not inventory_hosts:
        raise ValueError("Ansible inventory must specify at least one explicit target host (never 'all' by default).")
    validated: list[str] = []
    for h in inventory_hosts:
        clean = h.strip().lower()
        if clean in {"all", "*"}:
            raise ValueError("Wildcard Ansible target 'all' is prohibited; select explicit authorized hosts.")
        if clean not in authorized_ssh_identities:
            raise PermissionError(f"Ansible host '{clean}' is not an authorized pinned SSH connection.")
        validated.append(clean)
    return validated


def audit_ansible_playbook(playbook_yaml: str) -> tuple[list[AnsibleAuditFinding], list[dict[str, Any]]]:
    """Parse and security-audit an Ansible playbook; blocks unsafe modules, become, and check_mode overrides."""
    findings: list[AnsibleAuditFinding] = []
    try:
        plays = yaml.safe_load(playbook_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid Ansible playbook YAML: {exc}") from None
    if not isinstance(plays, list) or not plays:
        raise ValueError("Ansible playbook must be a non-empty YAML list of plays.")

    parsed_tasks: list[dict[str, Any]] = []
    include_keys = ("include_tasks", "import_tasks", "include_role", "import_role", "ansible.builtin.include_tasks", "ansible.builtin.import_tasks", "ansible.builtin.include_role", "ansible.builtin.import_role")

    def _audit_task_list(tasks: Any) -> None:
        if not isinstance(tasks, list):
            return
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if task.get("become") is True:
                findings.append(AnsibleAuditFinding(
                    rule_id="ANS001_PRIVILEGE_ESCALATION",
                    severity="HIGH",
                    blocking=True,
                    message=f"Task '{task.get('name', 'unnamed')}' enables 'become: true'.",
                ))
            if task.get("check_mode") is False:
                findings.append(AnsibleAuditFinding(
                    rule_id="ANS002_CHECK_MODE_OVERRIDE",
                    severity="HIGH",
                    blocking=True,
                    message=f"Task '{task.get('name', 'unnamed')}' overrides 'check_mode: false'.",
                ))
            if task.get("delegate_to"):
                findings.append(AnsibleAuditFinding(
                    rule_id="ANS003_DELEGATE_TO",
                    severity="HIGH",
                    blocking=True,
                    message=f"Unexpected task delegation ('delegate_to: {task.get('delegate_to')}') is blocked.",
                ))
            for inc in include_keys:
                if inc in task:
                    findings.append(AnsibleAuditFinding(
                        rule_id="ANS005_UNREVIEWED_INCLUDE",
                        severity="HIGH",
                        blocking=True,
                        message=f"Unreviewed dynamic include/role '{inc}' is blocked.",
                    ))
            for mod in UNSAFE_ANSIBLE_MODULES:
                if mod in task:
                    findings.append(AnsibleAuditFinding(
                        rule_id="ANS004_UNSAFE_MODULE",
                        severity="HIGH",
                        blocking=True,
                        message=f"Unsafe arbitrary execution module '{mod}' is blocked.",
                    ))
            for nested_key in ("block", "rescue", "always"):
                if nested_key in task:
                    _audit_task_list(task.get(nested_key))
            parsed_tasks.append(task)

    for play in plays:
        if not isinstance(play, dict):
            continue
        if str(play.get("hosts", "")).strip().lower() in {"all", "*"}:
            findings.append(AnsibleAuditFinding(
                rule_id="ANS006_WILDCARD_HOSTS",
                severity="HIGH",
                blocking=True,
                message="Wildcard play 'hosts: all' is prohibited.",
            ))
        if play.get("connection") == "local":
            findings.append(AnsibleAuditFinding(
                rule_id="ANS007_LOCAL_CONNECTION",
                severity="HIGH",
                blocking=True,
                message="Ansible 'connection: local' is blocked.",
            ))
        if play.get("roles"):
            findings.append(AnsibleAuditFinding(
                rule_id="ANS005_UNREVIEWED_INCLUDE",
                severity="HIGH",
                blocking=True,
                message="Unreviewed play 'roles' list is blocked.",
            ))
        if play.get("become") is True:
            findings.append(AnsibleAuditFinding(
                rule_id="ANS001_PRIVILEGE_ESCALATION",
                severity="HIGH",
                blocking=True,
                message="Unreviewed 'become: true' privilege escalation is blocked.",
            ))
        for section in ("pre_tasks", "tasks", "post_tasks", "handlers"):
            _audit_task_list(play.get(section, []) or [])
    return findings, parsed_tasks


class LiveAnsibleCliAdapter:
    """Production Ansible CLI adapter (explicitly rejects unsupported native Windows control node)."""

    def __init__(self, *, timeout: float = 120.0):
        self.timeout = timeout

    def check_control_node_support(self) -> tuple[bool, str]:
        if os.name == "nt":
            return False, "Ansible control node is not natively supported on Windows; dispatch via authorized Linux SSH/Local Agent controller."
        exe = shutil.which("ansible-playbook")
        if not exe:
            return False, "ansible-playbook CLI is not installed on this host."
        return True, exe

    def run_playbook(self, *, playbook_path: Path, inventory_path: Path, check_mode: bool = True) -> str:
        ok, info = self.check_control_node_support()
        if not ok:
            raise RuntimeError(info)
        args = [info, "-i", str(inventory_path), str(playbook_path)]
        if check_mode:
            args.append("--check")
        proc = subprocess.run(args, capture_output=True, text=True, timeout=self.timeout, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"ansible-playbook failed ({proc.returncode}): {(proc.stderr or proc.stdout)[:300]}")
        return proc.stdout


class StatefulAnsibleHarness:
    """Explicitly injected controlled Ansible execution harness for deterministic verification."""

    def __init__(self, *, authorized_root: str = "/srv/app"):
        self.authorized_root = authorized_root
        self.revoked = False
        self.fail_host: str | None = None
        self.host_files: dict[str, dict[str, str]] = {}
        self.run_count = 0

    def execute_playbook(
        self,
        *,
        playbook_yaml: str,
        target_hosts: list[str],
        pinned_identities: dict[str, SshHostIdentity],
        presented_identities: dict[str, SshHostIdentity],
        authorized_root: str,
        check_mode: bool = False,
    ) -> dict[str, dict[str, Any]]:
        if self.revoked:
            raise PermissionError("Ansible SSH connection or grant is revoked.")
        findings, tasks = audit_ansible_playbook(playbook_yaml)
        blocking = [f for f in findings if f.blocking]
        if blocking:
            raise ValueError(f"Ansible playbook audit blocked: {blocking[0].rule_id} - {blocking[0].message}")

        per_host: dict[str, dict[str, Any]] = {}
        for host in target_hosts:
            ok, msg = verify_pinned_host_key(pinned=pinned_identities[host], presented=presented_identities[host])
            if not ok:
                raise PermissionError(msg)
            if self.fail_host == host:
                per_host[host] = {"status": "UNREACHABLE_OR_FAILED", "changed": False, "verified_sha256": None}
                continue
            files = self.host_files.setdefault(host, {})
            last_sha = None
            for task in tasks:
                mod = next((m for m in SAFE_ANSIBLE_MODULES if m in task), None)
                if mod is None:
                    raise ValueError(f"Task '{task.get('name', 'unnamed')}' uses unsupported Ansible module.")
                params = task[mod] or {}
                dest = validate_remote_path(authorized_root, str(params.get("dest") or params.get("path") or ""))
                content = str(params.get("content") or params.get("line") or "configured\n")
                if not check_mode:
                    files[dest] = content
                    last_sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
            per_host[host] = {
                "status": "CHECK_PREVIEW" if check_mode else "SUCCEEDED",
                "changed": True,
                "verified_sha256": last_sha,
            }
        if not check_mode:
            self.run_count += 1
        return per_host


def prepare_ansible_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    playbook_yaml: str,
    target_hosts: list[str],
    authorized_ssh_identities: dict[str, SshHostIdentity],
    authorized_root: str,
    check_mode_preview: str = "",
) -> AnsibleExecutionProposal:
    validated_hosts = validate_ansible_inventory(
        inventory_hosts=target_hosts, authorized_ssh_identities=authorized_ssh_identities
    )
    findings, _tasks = audit_ansible_playbook(playbook_yaml)
    blocking = [f for f in findings if f.blocking]
    if blocking:
        raise ValueError(f"Ansible playbook audit blocked: {blocking[0].rule_id} - {blocking[0].message}")
    pb_digest = hashlib.sha256(playbook_yaml.encode("utf-8")).hexdigest()
    inv_digest = hashlib.sha256(",".join(sorted(validated_hosts)).encode("utf-8")).hexdigest()
    fps = {h: authorized_ssh_identities[h].fingerprint_sha256 for h in validated_hosts}
    payload = {
        "target_hosts": validated_hosts,
        "host_fingerprints": fps,
        "playbook_digest": pb_digest,
        "inventory_digest": inv_digest,
        "authorized_root": authorized_root,
    }
    return AnsibleExecutionProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        target_hosts=validated_hosts,
        host_fingerprints=fps,
        playbook_digest=pb_digest,
        inventory_digest=inv_digest,
        authorized_root=authorized_root,
        check_mode_preview=check_mode_preview,
        digest=_stable_digest(payload),
        summary=f"Run reviewed Ansible playbook on {', '.join(validated_hosts)}",
    )


def issue_ansible_approval(
    *,
    proposal: AnsibleExecutionProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> AnsibleApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("Ansible approval blocked in read_only autonomy mode.")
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
        raise PermissionError(f"Role '{approver_role}' cannot approve Ansible execution.")
    return AnsibleApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"ans_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


class AnsibleExecutionEngine:
    """Governed Ansible configuration execution engine with per-host verification."""

    def __init__(self, adapter: StatefulAnsibleHarness | LiveAnsibleCliAdapter):
        self.adapter = adapter
        self.receipts: dict[str, AnsibleExecutionVerification] = {}

    def run_playbook(
        self,
        *,
        proposal: AnsibleExecutionProposal,
        approval: AnsibleApprovalEnvelope,
        operation_id: str,
        playbook_yaml: str,
        pinned_identities: dict[str, SshHostIdentity],
        presented_identities: dict[str, SshHostIdentity],
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> AnsibleExecutionVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"Ansible execution blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("Ansible execution blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("Ansible SSH connection or grant is revoked.")
        if hashlib.sha256(playbook_yaml.encode("utf-8")).hexdigest() != proposal.playbook_digest:
            raise ValueError("Playbook drifted since approval; re-approval required.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the Ansible execution proposal digest.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]
        if not isinstance(self.adapter, StatefulAnsibleHarness):
            raise RuntimeError("Production Ansible execution requires an authorized Linux controller / SSH route.")

        per_host = self.adapter.execute_playbook(
            playbook_yaml=playbook_yaml,
            target_hosts=proposal.target_hosts,
            pinned_identities=pinned_identities,
            presented_identities=presented_identities,
            authorized_root=proposal.authorized_root,
            check_mode=False,
        )
        all_ok = all(v.get("status") == "SUCCEEDED" for v in per_host.values())
        ver = AnsibleExecutionVerification(
            operation_id=operation_id,
            state="SUCCEEDED" if all_ok else "RECONCILIATION_REQUIRED",
            verified=all_ok,
            per_host_results=per_host,
            evidence_summary=f"Ansible executed on {len(per_host)} host(s): {'all succeeded' if all_ok else 'partial failure'}",
        )
        self.receipts[operation_id] = ver
        return ver
