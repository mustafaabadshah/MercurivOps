from dataclasses import asdict, dataclass

from foundation import policy


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    risk_level: str
    mutates_state: bool
    supports_dry_run: bool = True
    supports_idempotency: bool = True


TOOL_REGISTRY = {
    "mercurivops.repository.read": ToolDefinition(
        "mercurivops.repository.read", "Read indexed repository files and symbols", "R0", False,
    ),
    "mercurivops.knowledge.read": ToolDefinition(
        "mercurivops.knowledge.read", "Read workspace-scoped technology evidence", "R0", False,
    ),
    "mercurivops.device.read": ToolDefinition(
        "mercurivops.device.read", "Read enrolled device inventory", "R0", False,
    ),
    "mercurivops.security.scan": ToolDefinition(
        "mercurivops.security.scan", "Run DevSecOps secret, workflow, and container scan", "R0", False,
    ),
    "mercurivops.sandbox.validate": ToolDefinition(
        "mercurivops.sandbox.validate", "Run syntax and workflow validation in isolated sandbox", "R1", False,
    ),
    "mercurivops.gitops.plan": ToolDefinition(
        "mercurivops.gitops.plan", "Generate and dry-run Kubernetes/OpenTofu GitOps manifests", "R1", False,
    ),
    "mercurivops.github.branch_pr": ToolDefinition(
        "mercurivops.github.branch_pr", "Create branch, commit approved patch, and open PR", "R2", True,
    ),
    "mercurivops.cloud.deploy_staging": ToolDefinition(
        "mercurivops.cloud.deploy_staging", "Stage or approve non-production deployment", "R3", True,
    ),
    "mercurivops.cloud.deploy_prod": ToolDefinition(
        "mercurivops.cloud.deploy_prod", "Production deployment gate (never exceeds L2)", "R4", True,
    ),
}


def list_tools():
    return [asdict(tool) for tool in TOOL_REGISTRY.values()]


def invoke_tool(
    tool_name: str,
    *,
    actor_role: str,
    dry_run: bool = True,
    plan_approved: bool = False,
    digest_matches: bool = False,
    approval_expired: bool = False,
    repo_revoked: bool = False,
    needs_index: bool = False,
    kill_switch_state: str = "normal",
    max_autonomy: str = "L2",
):
    """Gate every tool invocation through schema lookup, kill switch, autonomy, and policy."""
    tool = TOOL_REGISTRY.get(tool_name)
    if not tool:
        return {"allowed": False, "reason": f"Unregistered tool: {tool_name}"}

    action = tool_name.removeprefix("mercurivops.")
    decision = policy.evaluate(
        action=action,
        actor_role=actor_role,
        plan_approved=plan_approved,
        digest_matches=digest_matches,
        approval_expired=approval_expired,
        repo_revoked=repo_revoked,
        needs_index=needs_index,
        kill_switch_state=kill_switch_state,
        max_autonomy=max_autonomy,
    )
    if dry_run and kill_switch_state != "emergency_halt":
        return {
            "allowed": True,
            "dry_run": True,
            "would_allow_execute": decision.allowed,
            "risk_level": decision.risk_level,
            "effective_autonomy": decision.effective_autonomy,
            "reason": decision.reason,
        }
    return {
        "allowed": decision.allowed,
        "dry_run": False,
        "risk_level": decision.risk_level,
        "effective_autonomy": decision.effective_autonomy,
        "reason": decision.reason,
    }
