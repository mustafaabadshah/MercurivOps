"""Governed Terraform and OpenTofu validation, saved-plan security, state protection, and execution (M56)."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.github_engineering import redact_ci_logs

IacEngineKind = Literal["terraform", "opentofu"]

_SECRET_OUTPUT_RE = re.compile(
    r"(?:(?:AWS_SECRET_ACCESS_KEY|ARM_CLIENT_SECRET|GOOGLE_CREDENTIALS|TF_VAR_secret|TF_TOKEN)\s*=\s*\S+|\"(?:password|secret|private_key|token)\"\s*:\s*\"[^\"]+\")",
    re.IGNORECASE,
)


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def redact_iac_output(raw: str, *, max_bytes: int = 8192) -> tuple[str, int, bool]:
    extra = 0

    def _sub(_m: re.Match[str]) -> str:
        nonlocal extra
        extra += 1
        return "[REDACTED]"

    pre = _SECRET_OUTPUT_RE.sub(_sub, raw)
    cleaned, count, trunc = redact_ci_logs(pre, max_bytes=max_bytes)
    return cleaned, count + extra, trunc


class IacAuditFinding(BaseModel):
    rule_id: str
    severity: Literal["HIGH", "MEDIUM", "LOW"]
    blocking: bool = False
    message: str


class IacPlanSummary(BaseModel):
    engine: IacEngineKind
    saved_plan_sha256: str
    create_count: int = 0
    update_count: int = 0
    delete_count: int = 0
    replace_count: int = 0
    noop_count: int = 0
    has_unknowns: bool = False
    destructive_actions: list[str] = Field(default_factory=list)
    risk_level: Literal["LOW", "MEDIUM", "HIGH"] = "LOW"
    estimated_monthly_cost_usd: float | None = None
    cost_unknown: bool = True


class IacStateReference(BaseModel):
    engine: IacEngineKind
    backend_type: str = "local"
    workspace_name: str = "default"
    lineage: str
    serial: int
    resource_count: int
    lock_enabled: bool = True
    observed_at: str = Field(default_factory=_utcnow)


class IacApplyProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    device_id: str | None = None
    engine: IacEngineKind
    engine_version: str
    config_digest: str
    lockfile_digest: str
    backend_identity: str
    workspace_name: str = "default"
    plan_summary: IacPlanSummary
    state_serial_at_plan: int = 0
    digest: str
    summary: str


class IacApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class IacApplyVerification(BaseModel):
    operation_id: str
    engine: IacEngineKind
    state: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED", "BLOCKED"]
    verified: bool
    saved_plan_sha256: str
    resulting_state: IacStateReference | None = None
    drift_detected: bool = False
    evidence_summary: str


def audit_iac_configuration(tf_content: str) -> list[IacAuditFinding]:
    """Static security & dependency audit for Terraform / OpenTofu HCL."""
    findings: list[IacAuditFinding] = []
    low = tf_content.lower()
    if 'provisioner "local-exec"' in low or "provisioner 'local-exec'" in low:
        findings.append(IacAuditFinding(
            rule_id="IAC001_LOCAL_EXEC",
            severity="HIGH",
            blocking=True,
            message="Unreviewed local-exec provisioner blocked from governed execution.",
        ))
    if 'provisioner "remote-exec"' in low or "provisioner 'remote-exec'" in low:
        findings.append(IacAuditFinding(
            rule_id="IAC002_REMOTE_EXEC",
            severity="HIGH",
            blocking=True,
            message="Unreviewed remote-exec provisioner blocked from governed execution.",
        ))
    if 'data "external"' in low:
        findings.append(IacAuditFinding(
            rule_id="IAC003_EXTERNAL_DATA_SOURCE",
            severity="HIGH",
            blocking=True,
            message="External data source executes arbitrary local binaries and is blocked.",
        ))
    if re.search(r'source\s*=\s*"(?:git::|http://)', low):
        findings.append(IacAuditFinding(
            rule_id="IAC004_MUTABLE_MODULE_SOURCE",
            severity="MEDIUM",
            blocking=False,
            message="Module source should pin an immutable commit SHA or verified registry version.",
        ))
    if "-lock=false" in low:
        findings.append(IacAuditFinding(
            rule_id="IAC005_LOCK_DISABLED",
            severity="HIGH",
            blocking=True,
            message="Disabling state locking (-lock=false) is prohibited.",
        ))
    return findings


class LiveIacCliAdapter:
    """Production Terraform / OpenTofu CLI adapter (shell=False, locking preserved)."""

    def __init__(self, *, engine: IacEngineKind = "opentofu", timeout: float = 120.0):
        self.engine = engine
        self.binary_name = "tofu" if engine == "opentofu" else "terraform"
        self.timeout = timeout

    def _binary(self) -> str:
        exe = shutil.which(self.binary_name)
        if not exe:
            raise RuntimeError(f"IaC CLI '{self.binary_name}' is not installed on this device.")
        return exe

    def _run(self, args: list[str], *, cwd: Path) -> str:
        exe = self._binary()
        proc = subprocess.run([exe, *args], cwd=str(cwd), capture_output=True, text=True, timeout=self.timeout, check=False)
        if proc.returncode != 0:
            cleaned, _, _ = redact_iac_output((proc.stderr or proc.stdout)[:400])
            raise RuntimeError(f"{self.binary_name} failed ({proc.returncode}): {cleaned}")
        return proc.stdout

    def validate(self, *, config_dir: Path) -> dict[str, Any]:
        out = self._run(["validate", "-json"], cwd=config_dir)
        return json.loads(out)

    def plan_to_file(self, *, config_dir: Path, plan_file: Path) -> bytes:
        self._run(["plan", "-input=false", "-lock=true", f"-out={plan_file}"], cwd=config_dir)
        return plan_file.read_bytes()

    def apply_saved_plan(self, *, config_dir: Path, plan_file: Path) -> str:
        return self._run(["apply", "-input=false", "-lock=true", str(plan_file)], cwd=config_dir)


class StatefulIacHarness:
    """Explicitly injected controlled Terraform/OpenTofu harness for deterministic verification."""

    def __init__(self, *, engine: IacEngineKind = "opentofu"):
        self.engine: IacEngineKind = engine
        self.engine_version = "1.8.8-harness" if engine == "opentofu" else "1.9.8-harness"
        self.revoked = False
        self.lock_held = False
        self.fail_next_apply = False
        self.drop_next_response = False
        self.state = IacStateReference(
            engine=engine,
            backend_type="local",
            workspace_name="default",
            lineage="lin_m56_001",
            serial=1,
            resource_count=0,
            lock_enabled=True,
        )
        self.saved_plans: dict[str, tuple[bytes, IacPlanSummary]] = {}
        self.apply_count = 0

    def create_saved_plan(
        self,
        *,
        config_content: str,
        create_count: int = 2,
        update_count: int = 0,
        delete_count: int = 0,
        replace_count: int = 0,
        estimated_cost_usd: float | None = None,
    ) -> IacPlanSummary:
        if self.revoked:
            raise PermissionError("IaC connection or grant is revoked.")
        findings = audit_iac_configuration(config_content)
        blocking = [f for f in findings if f.blocking]
        if blocking:
            raise ValueError(f"IaC security audit blocked plan: {blocking[0].rule_id} - {blocking[0].message}")

        destructive: list[str] = []
        if delete_count > 0:
            destructive.append(f"destroy:{delete_count}")
        if replace_count > 0:
            destructive.append(f"replace:{replace_count}")
        risk: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH" if destructive else ("MEDIUM" if update_count > 0 else "LOW")

        plan_obj = {
            "engine": self.engine,
            "config_sha": hashlib.sha256(config_content.encode("utf-8")).hexdigest(),
            "serial": self.state.serial,
            "create": create_count,
            "update": update_count,
            "delete": delete_count,
            "replace": replace_count,
            "nonce": uuid.uuid4().hex[:8],
        }
        plan_bytes = json.dumps(plan_obj, sort_keys=True).encode("utf-8")
        plan_sha = hashlib.sha256(plan_bytes).hexdigest()
        summary = IacPlanSummary(
            engine=self.engine,
            saved_plan_sha256=plan_sha,
            create_count=create_count,
            update_count=update_count,
            delete_count=delete_count,
            replace_count=replace_count,
            has_unknowns=False,
            destructive_actions=destructive,
            risk_level=risk,
            estimated_monthly_cost_usd=estimated_cost_usd,
            cost_unknown=(estimated_cost_usd is None),
        )
        self.saved_plans[plan_sha] = (plan_bytes, summary)
        return summary

    def apply_saved_plan(self, *, saved_plan_sha256: str) -> IacStateReference:
        if self.revoked:
            raise PermissionError("IaC connection or grant is revoked.")
        if self.lock_held:
            raise RuntimeError("State lock contention: another apply holds the infrastructure state lock.")
        if saved_plan_sha256 not in self.saved_plans:
            raise KeyError("Saved plan artifact not found or substituted.")
        if self.fail_next_apply:
            self.fail_next_apply = False
            raise RuntimeError("Simulated provider partial apply failure.")
        plan_bytes, summary = self.saved_plans[saved_plan_sha256]
        rehashed = hashlib.sha256(plan_bytes).hexdigest().lower()
        if rehashed != saved_plan_sha256.lower():
            raise PermissionError("Saved plan bytes mutated after plan creation; re-plan required.")
        self.state = IacStateReference(
            engine=self.engine,
            backend_type=self.state.backend_type,
            workspace_name=self.state.workspace_name,
            lineage=self.state.lineage,
            serial=self.state.serial + 1,
            resource_count=max(0, self.state.resource_count + summary.create_count - summary.delete_count),
            lock_enabled=True,
        )
        self.apply_count += 1
        if self.drop_next_response:
            self.drop_next_response = False
            raise RuntimeError("RECONCILIATION_REQUIRED: Connection lost after infrastructure apply.")
        return self.state


def prepare_iac_apply_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    device_id: str | None,
    engine: IacEngineKind,
    engine_version: str,
    config_digest: str,
    lockfile_digest: str,
    backend_identity: str,
    workspace_name: str,
    plan_summary: IacPlanSummary,
    state_serial_at_plan: int,
) -> IacApplyProposal:
    if plan_summary.engine != engine:
        raise ValueError(f"Engine mismatch: proposal '{engine}' != plan '{plan_summary.engine}' (no silent substitution).")
    payload = {
        "device_id": device_id,
        "engine": engine,
        "engine_version": engine_version,
        "config_digest": config_digest,
        "lockfile_digest": lockfile_digest,
        "backend_identity": backend_identity,
        "workspace_name": workspace_name,
        "saved_plan_sha256": plan_summary.saved_plan_sha256,
        "state_serial_at_plan": state_serial_at_plan,
        "destructive_actions": plan_summary.destructive_actions,
    }
    return IacApplyProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        device_id=device_id,
        engine=engine,
        engine_version=engine_version,
        config_digest=config_digest,
        lockfile_digest=lockfile_digest,
        backend_identity=backend_identity,
        workspace_name=workspace_name,
        plan_summary=plan_summary,
        state_serial_at_plan=state_serial_at_plan,
        digest=_stable_digest(payload),
        summary=f"Apply {engine} saved plan {plan_summary.saved_plan_sha256[:12]} (+{plan_summary.create_count}/~{plan_summary.update_count}/-{plan_summary.delete_count})",
    )


def issue_iac_approval(
    *,
    proposal: IacApplyProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
    allow_destructive: bool = False,
) -> IacApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("IaC apply approval blocked in read_only autonomy mode.")
    if proposal.plan_summary.destructive_actions and not allow_destructive:
        raise PermissionError(
            f"Destructive IaC plan ({', '.join(proposal.plan_summary.destructive_actions)}) blocked without explicit destructive authorization."
        )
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
        raise PermissionError(f"Role '{approver_role}' cannot approve IaC execution.")
    return IacApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"iac_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


class IacExecutionEngine:
    """Governed Terraform / OpenTofu apply engine enforcing saved-plan digests, locks, and verification."""

    def __init__(self, adapter: StatefulIacHarness | LiveIacCliAdapter):
        self.adapter = adapter
        self.receipts: dict[str, IacApplyVerification] = {}

    def apply_plan(
        self,
        *,
        proposal: IacApplyProposal,
        approval: IacApprovalEnvelope,
        operation_id: str,
        current_config_digest: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
        allow_destructive: bool = True,
    ) -> IacApplyVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"IaC apply blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("IaC apply blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("IaC connection or grant is revoked.")
        if proposal.plan_summary.destructive_actions and not allow_destructive:
            raise PermissionError("Destructive IaC apply blocked by workspace policy (allow_destructive=False).")
        if current_config_digest != proposal.config_digest:
            raise ValueError("Configuration source drift detected since saved plan was created; re-plan required.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the IaC saved-plan proposal digest.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]
        if not isinstance(self.adapter, StatefulIacHarness):
            raise RuntimeError("Production IaC apply requires Local Agent dispatch to an installed Terraform/OpenTofu binary.")

        if self.adapter.state.serial != proposal.state_serial_at_plan:
            raise ValueError(
                f"State serial changed ({proposal.state_serial_at_plan} -> {self.adapter.state.serial}); re-plan required."
            )
        new_state = self.adapter.apply_saved_plan(saved_plan_sha256=proposal.plan_summary.saved_plan_sha256)
        ver = IacApplyVerification(
            operation_id=operation_id,
            engine=proposal.engine,
            state="SUCCEEDED",
            verified=True,
            saved_plan_sha256=proposal.plan_summary.saved_plan_sha256,
            resulting_state=new_state,
            drift_detected=False,
            evidence_summary=f"Applied {proposal.engine} plan {proposal.plan_summary.saved_plan_sha256[:12]} -> state serial={new_state.serial}, resources={new_state.resource_count}",
        )
        self.receipts[operation_id] = ver
        return ver

    def reconcile_apply_operation(self, *, proposal: IacApplyProposal, operation_id: str) -> IacApplyVerification:
        if isinstance(self.adapter, StatefulIacHarness) and self.adapter.state.serial > proposal.state_serial_at_plan:
            ver = IacApplyVerification(
                operation_id=operation_id,
                engine=proposal.engine,
                state="SUCCEEDED",
                verified=True,
                saved_plan_sha256=proposal.plan_summary.saved_plan_sha256,
                resulting_state=self.adapter.state,
                evidence_summary=f"Reconciled {proposal.engine} apply: state serial advanced {proposal.state_serial_at_plan} -> {self.adapter.state.serial}.",
            )
            self.receipts[operation_id] = ver
            return ver
        return IacApplyVerification(
            operation_id=operation_id,
            engine=proposal.engine,
            state="RECONCILIATION_REQUIRED",
            verified=False,
            saved_plan_sha256=proposal.plan_summary.saved_plan_sha256,
            evidence_summary="State serial did not advance or backend unavailable; manual state inspection required.",
        )
