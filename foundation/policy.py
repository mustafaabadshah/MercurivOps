from dataclasses import dataclass

RISK_LEVELS = ("R0", "R1", "R2", "R3", "R4", "R5")
AUTONOMY_LEVELS = ("L0", "L1", "L2", "L3", "L4")
KILL_SWITCH_STATES = ("normal", "safe_mode", "emergency_halt")


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    risk_level: str
    reason: str
    requires_approval: bool = False
    effective_autonomy: str = "L0"


def classify_action(action):
    mapping = {
        "repository.read": "R0",
        "knowledge.read": "R0",
        "device.read": "R0",
        "security.scan": "R0",
        "plan.draft": "R0",
        "sandbox.validate": "R1",
        "local.workspace.patch": "R2",
        "github.branch_pr": "R2",
        "github.workflow_dispatch": "R2",
        "github.merge_pr": "R3",
        "cloud.deploy_staging": "R3",
        "aws.ec2.instance.stop": "R2",
        "azure.arm.vm.deallocate": "R2",
        "gcp.compute.instance.stop": "R2",
        "kubernetes.workload.deployment.restart": "R2",
        "cloud.deploy_prod": "R4",
        "repository.delete": "R5",
        "database.destroy": "R5",
        "git.force_push": "R5",
    }
    return mapping.get(action, "R4")


def _autonomy_rank(level: str) -> int:
    return AUTONOMY_LEVELS.index(level) if level in AUTONOMY_LEVELS else 0


def evaluate(
    *,
    action: str,
    actor_role: str,
    plan_approved: bool = False,
    digest_matches: bool = False,
    approval_expired: bool = False,
    repo_revoked: bool = False,
    needs_index: bool = False,
    kill_switch_state: str = "normal",
    max_autonomy: str = "L2",
) -> PolicyDecision:
    risk = classify_action(action)
    if kill_switch_state == "emergency_halt":
        return PolicyDecision(False, risk, "Global emergency halt is active; all agent actions are blocked.", True, "L0")
    if kill_switch_state == "safe_mode" and risk != "R0":
        return PolicyDecision(False, risk, "Safe mode is active; only read-only (R0/L0) actions are permitted.", True, "L0")
    if risk == "R5":
        return PolicyDecision(False, risk, "Destructive operations (R5) are blocked by default policy.", True, "L0")
    if repo_revoked or needs_index:
        return PolicyDecision(False, risk, "Repository grant is revoked or index snapshot is stale.", risk != "R0", "L0")
    if risk == "R0":
        return PolicyDecision(True, risk, "Read-only operation allowed for workspace member.", False, "L0")

    effective = max_autonomy if max_autonomy in AUTONOMY_LEVELS else "L2"
    if risk in {"R3", "R4"} and _autonomy_rank(effective) > _autonomy_rank("L2"):
        effective = "L2"

    if risk == "R1":
        if actor_role != "owner":
            return PolicyDecision(False, risk, "Workspace owner role required for sandbox execution.", True, effective)
        if not plan_approved or not digest_matches or approval_expired:
            return PolicyDecision(False, risk, "Valid, unexpired plan approval required before sandbox execution.", True, effective)
        return PolicyDecision(True, risk, "Isolated sandbox execution authorized under approved plan.", True, effective)

    if actor_role != "owner":
        return PolicyDecision(False, risk, "Authorized owner approval required for external mutations.", True, effective)
    if not plan_approved or not digest_matches or approval_expired:
        return PolicyDecision(False, risk, "Immutable, unexpired plan approval required for external mutation.", True, effective)
    if risk in {"R3", "R4"}:
        return PolicyDecision(True, risk, f"High-risk operation ({risk}) requires separate production gate (max L2).", True, "L2")
    return PolicyDecision(True, risk, f"External reversible operation ({risk}) authorized.", True, effective)
