import json
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Any

from foundation import github, policy, tools
from foundation.v3.connector_contract import ConnectorRegistry, Contract, ProjectReadContext
from foundation.v3.local_mutation import CAPABILITY, VERSION, PatchIntent


class ConnectorDenied(PermissionError):
    """A connector invocation failed local authorization or output policy."""


@dataclass(frozen=True)
class ReadAuthority:
    actor_role: str
    policy_tool: str
    permissions: frozenset[str]
    kill_switch_state: str


class ConnectorGateway:
    """Run registered connector reads after server-side policy and grant checks."""

    def __init__(self, registry: ConnectorRegistry):
        self.registry = registry

    def authorize_patch(self, intent: PatchIntent, approved_digest: str, *, actor_role: str,
                        permissions: frozenset[str], control: dict, now: int) -> None:
        if (intent.capability_id, intent.capability_version) != (CAPABILITY, VERSION):
            raise ConnectorDenied("Unsupported mutation capability.")
        if "WRITE_EXECUTION_WORKSPACE" not in permissions:
            raise ConnectorDenied("The directory grant does not permit execution-workspace writes.")
        decision = policy.evaluate(
            action="local.workspace.patch", actor_role=actor_role, plan_approved=bool(approved_digest),
            digest_matches=approved_digest == intent.digest(), approval_expired=now >= intent.deadline,
            kill_switch_state=control["kill_switch_state"], max_autonomy=control["max_autonomy"],
        )
        if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
            raise ConnectorDenied(decision.reason if not decision.allowed else "Workspace autonomy must permit approved mutations.")

    def authorize_mcp_mutation(self, intent: Any, approved_digest: str, *, actor_role: str,
                               permissions: frozenset[str], control: dict, now: int) -> None:
        if not {"project:read", "project:write"}.issubset(permissions):
            raise ConnectorDenied("Current project write permission is required for MCP mutations.")
        decision = policy.evaluate(
            action="local.workspace.patch", actor_role=actor_role, plan_approved=bool(approved_digest),
            digest_matches=approved_digest == intent.digest(), approval_expired=now >= intent.deadline,
            kill_switch_state=control["kill_switch_state"], max_autonomy=control["max_autonomy"],
        )
        if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
            raise ConnectorDenied(decision.reason if not decision.allowed else "Workspace autonomy must permit approved MCP mutations.")

    def read(
        self, connector_id: str, version: str, capability_id: str, arguments: dict,
        *, authority: ReadAuthority, context: Any, revalidate: Callable[[], None],
        deadline: float | None = None,
    ) -> Contract:
        operation = self.registry.operation(connector_id, version, capability_id)
        contract = operation.contract
        if contract.mutates_state or contract.risk != "R0" or contract.approval != "none":
            raise ConnectorDenied("This gateway permits registered read operations only.")
        if not set(contract.required_permissions).issubset(authority.permissions):
            raise ConnectorDenied("Connector grant does not cover this operation.")
        decision = tools.invoke_tool(
            authority.policy_tool, actor_role=authority.actor_role, dry_run=False,
            kill_switch_state=authority.kill_switch_state, max_autonomy="L0",
        )
        if not decision["allowed"] or decision["risk_level"] != "R0":
            raise ConnectorDenied(decision["reason"])
        start = monotonic()
        expires = min(deadline, start + contract.timeout_seconds) if deadline is not None else start + contract.timeout_seconds
        if monotonic() >= expires:
            raise TimeoutError("Connector read deadline expired.")
        if isinstance(context, ProjectReadContext):
            context = ProjectReadContext(
                snapshot=context.snapshot,
                configuration=context.configuration,
                credential=context.credential,
                outer_deadline=expires,
                kill_switch_state=authority.kill_switch_state,
            )
        result = self.registry.invoke_read(connector_id, version, capability_id, arguments, context)
        serialized = result.model_dump_json()
        raw_credential = context.credential if isinstance(context, ProjectReadContext) else None
        if not github.safe_text(serialized) or (raw_credential and (
            raw_credential in serialized or json.dumps(raw_credential, ensure_ascii=False)[1:-1] in serialized
        )):
            raise ConnectorDenied("Connector output was withheld by credential filtering.")
        revalidate()
        if monotonic() >= expires:
            raise TimeoutError("Connector read deadline expired.")
        return result
