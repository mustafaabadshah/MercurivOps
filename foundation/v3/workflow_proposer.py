"""Workspace/tenant-scoped workflow proposer composition and authorization (M40-A).

Proposal permission and live-provider authorization are modelled as separate
decisions:

* ``proposal_permission`` answers "may this authenticated workspace actor ask
  for an engineering proposal for this project?" — membership alone is enough
  for *offline* proposal adapters only.
* ``live_provider_authorization`` answers "may a live/paid provider be called?"
  — this requires explicit operator enablement, pinned provider+model, a cost
  guard, workspace-owned BYOK configuration, and server-side sanctioned
  credential resolution. Workspace membership never implies this permission.

Offline proposers are deterministic/scripted fixtures and are explicitly
labelled in ``describe()`` as not live-model quality evidence.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from foundation.models import NATIVE_PROVIDERS, PROVIDERS
from foundation.store import (
    Member,
    Project,
    Workspace,
    WorkspaceModel,
    WorkspaceProviderKey,
)
from foundation.v3.github_engineering import redact_ci_logs

PROPOSER_MODES = ("disabled", "offline_deterministic", "offline_scripted_fixture", "live")
TRUTHY = {"1", "true", "yes", "on"}
WORKSPACE_ROLES = {"owner", "admin", "member"}
ALL_PROVIDERS = {**PROVIDERS, **NATIVE_PROVIDERS}
OFFLINE_DETERMINISTIC_MODEL = "offline-deterministic-diagnosis-v1"
OFFLINE_SCRIPTED_MODEL = "offline-scripted-fixture-v1"


class WorkflowConfigurationError(RuntimeError):
    """Invalid or unsafe workflow configuration; startup fails closed."""


class ProposerAuthorizationError(PermissionError):
    """Proposal/live-provider authorization denial with a stable reason code."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "MODEL_NOT_AUTHORIZED",
        decision: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.decision = decision or {}


def _truthy(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in TRUTHY


def _bounded(value: str, limit: int) -> str:
    cleaned, _count, _truncated = redact_ci_logs(str(value), max_bytes=max(64, limit))
    text = cleaned.strip()
    return text[:limit] if text else "Unavailable."


@dataclass(frozen=True)
class WorkflowProposerConfig:
    mode: str = "disabled"
    live_provider: str | None = None
    live_model: str | None = None
    live_max_cost_usd: float = 0.0
    live_verified_zero_cost: bool = False
    operator_live_enabled: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> WorkflowProposerConfig:
        source = os.environ if env is None else env
        mode = str(source.get("MERCURIVOPS_WORKFLOW_PROPOSER_MODE", "disabled")).strip().lower() or "disabled"
        if mode not in PROPOSER_MODES:
            raise WorkflowConfigurationError(
                f"MERCURIVOPS_WORKFLOW_PROPOSER_MODE must be one of {', '.join(PROPOSER_MODES)}."
            )
        raw_cost = str(source.get("MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD", "") or "").strip()
        max_cost = 0.0
        if raw_cost:
            try:
                max_cost = float(raw_cost)
            except ValueError:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD must be a number."
                ) from None
            if max_cost < 0 or max_cost != max_cost:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD must be a non-negative finite number."
                )
        provider = str(source.get("MERCURIVOPS_WORKFLOW_LIVE_PROVIDER", "") or "").strip().lower() or None
        model = str(source.get("MERCURIVOPS_WORKFLOW_LIVE_MODEL", "") or "").strip() or None
        if mode == "live":
            if provider is not None and provider not in ALL_PROVIDERS:
                raise WorkflowConfigurationError(
                    "MERCURIVOPS_WORKFLOW_LIVE_PROVIDER is not a supported provider."
                )
        elif provider is not None and provider not in ALL_PROVIDERS:
            raise WorkflowConfigurationError(
                "MERCURIVOPS_WORKFLOW_LIVE_PROVIDER is not a supported provider."
            )
        return cls(
            mode=mode,
            live_provider=provider,
            live_model=model,
            live_max_cost_usd=max_cost,
            live_verified_zero_cost=_truthy(source.get("MERCURIVOPS_WORKFLOW_LIVE_VERIFIED_ZERO_COST")),
            operator_live_enabled=_truthy(source.get("MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED")),
        )


def _workspace_byok_state(db, workspace_id: str, provider: str | None, model: str | None) -> dict[str, Any]:
    """Inspect workspace-owned model/key configuration without decrypting anything."""
    row = db.get(WorkspaceModel, workspace_id)
    configured = bool(
        row is not None
        and provider is not None
        and str(row.provider or "").strip().lower() == provider
        and str(row.model or "").strip() == str(model or "").strip()
    )
    key_present = False
    if provider:
        key_row = db.get(WorkspaceProviderKey, (workspace_id, provider))
        if key_row is not None and str(key_row.ciphertext or "").strip():
            key_present = True
        if provider == "openai":
            workspace = db.get(Workspace, workspace_id)
            if workspace is not None and str(workspace.model_key or "").strip():
                key_present = True
    provider_meta = ALL_PROVIDERS.get(provider or "")
    requires_key = bool(provider_meta.requires_key) if provider_meta is not None else True
    return {
        "workspace_model_configured": configured,
        "byok_key_present": key_present,
        "provider_requires_key": requires_key,
    }


def evaluate_proposer_authorization(
    db,
    *,
    workspace_id: str,
    project_id: str,
    actor_id: str,
    actor_role: str,
    mode: str,
    config: WorkflowProposerConfig,
    credential_resolver: Callable[[Any, str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Evaluate proposal permission and live-provider authorization separately."""
    actor_id_text = str(actor_id or "")
    role_text = str(actor_role or "").strip().lower()
    lowered_actor = actor_id_text.lower()
    human_actor = not (lowered_actor in {"agent", "model"} or lowered_actor.startswith(("agent:", "model:")))
    member = db.get(Member, (workspace_id, actor_id_text))
    project = db.get(Project, project_id)
    membership_ok = bool(
        human_actor
        and member is not None
        and str(member.status or "").upper() == "ACTIVE"
        and str(member.role or "").strip().lower() == role_text
        and role_text in WORKSPACE_ROLES
        and project is not None
        and project.workspace_id == workspace_id
    )
    proposal_permission: dict[str, Any] = {
        "allowed": membership_ok,
        "reason": "PROPOSAL_PERMISSION_GRANTED_OFFLINE" if membership_ok and mode != "live" else (
            "PROPOSAL_PERMISSION_GRANTED" if membership_ok else (
                "NON_HUMAN_ACTOR_DENIED" if not human_actor else "WORKSPACE_MEMBERSHIP_REQUIRED"
            )
        ),
        "actor_id": actor_id_text,
        "actor_role": role_text,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "human_actor": human_actor,
        "offline_only": mode != "live",
    }

    live_provider = (config.live_provider or "").strip().lower() or None
    live_model = (config.live_model or "").strip() or None
    byok = _workspace_byok_state(db, workspace_id, live_provider, live_model)
    cost_guard = {
        "max_cost_usd": float(config.live_max_cost_usd),
        "verified_zero_cost": bool(config.live_verified_zero_cost),
        "satisfied": bool(config.live_max_cost_usd > 0.0 or config.live_verified_zero_cost),
    }
    live_reason = "LIVE_MODEL_NOT_REQUESTED"
    credential_ok = False
    resolved_key: str | None = None
    if mode == "live":
        if not membership_ok:
            live_reason = "PROPOSAL_PERMISSION_REQUIRED"
        elif not config.operator_live_enabled:
            live_reason = "LIVE_MODEL_NOT_ENABLED"
        elif not live_provider or not live_model:
            live_reason = "LIVE_MODEL_NOT_CONFIGURED"
        elif live_provider == "local" or live_provider not in ALL_PROVIDERS:
            live_reason = "LIVE_MODEL_PROVIDER_UNSUPPORTED"
        elif not cost_guard["satisfied"]:
            live_reason = "LIVE_MODEL_COST_GUARD_REQUIRED"
        elif not byok["workspace_model_configured"]:
            live_reason = "LIVE_MODEL_WORKSPACE_BYOK_NOT_CONFIGURED"
        elif not byok["byok_key_present"] and byok["provider_requires_key"]:
            live_reason = "LIVE_MODEL_WORKSPACE_KEY_NOT_CONFIGURED"
        elif credential_resolver is None:
            live_reason = "LIVE_MODEL_CREDENTIAL_RESOLUTION_UNAVAILABLE"
        else:
            try:
                resolved_key = credential_resolver(db, workspace_id, live_provider)
                credential_ok = bool(resolved_key) or not byok["provider_requires_key"]
            except Exception:
                resolved_key = None
                credential_ok = False
            if not credential_ok:
                live_reason = "LIVE_MODEL_CREDENTIAL_UNAVAILABLE"
            else:
                live_reason = "LIVE_MODEL_AUTHORIZED"
    live_authorization: dict[str, Any] = {
        "allowed": bool(mode == "live" and live_reason == "LIVE_MODEL_AUTHORIZED"),
        "reason": live_reason,
        "requested": mode == "live",
        "operator_live_enabled": bool(config.operator_live_enabled),
        "provider": live_provider,
        "model": live_model,
        "cost_guard": cost_guard,
        "byok": byok,
        "credential_resolution": "sanctioned_server_side" if credential_ok else "unavailable",
        "live_calls": False,
    }
    return {
        "proposal_permission": proposal_permission,
        "live_provider_authorization": live_authorization,
        "mode": mode,
        "workspace_id": workspace_id,
        "project_id": project_id,
        "_resolved_key": resolved_key,
    }


def _public_decision(decision: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in decision.items() if not str(k).startswith("_")}


def _offline_describe(model: str, label: str, decision: dict[str, Any]) -> dict[str, Any]:
    public = _public_decision(decision)
    return {
        "provider": "mercurivops-offline",
        "model": model,
        "live_calls": False,
        "offline": True,
        "offline_quality_label": label,
        "authorization_mode": "offline_proposal_permission_only",
        "proposal_permission": public.get("proposal_permission"),
        "live_provider_authorization": public.get("live_provider_authorization"),
    }


class OfflineDeterministicProposer:
    """Grounded deterministic proposer that never claims live-model reasoning."""

    def __init__(self, decision: dict[str, Any]) -> None:
        self.authorization_decision = _public_decision(decision)
        self._describe = _offline_describe(
            OFFLINE_DETERMINISTIC_MODEL,
            "OFFLINE_DETERMINISTIC_NOT_LIVE_MODEL_QUALITY",
            decision,
        )

    def describe(self) -> dict[str, Any]:
        return dict(self._describe)

    def propose(self, **kwargs: Any) -> Any:
        raise ValueError(
            "OFFLINE_PROPOSAL_UNSUPPORTED: offline deterministic mode does not synthesize patches; "
            "use live authorization or the explicit offline scripted fixture mode."
        )


class OfflineScriptedFixtureProposer(OfflineDeterministicProposer):
    """Explicit scripted offline fixture adapter for end-to-end journey testing."""

    def __init__(self, decision: dict[str, Any]) -> None:
        super().__init__(decision)
        self._describe = _offline_describe(
            OFFLINE_SCRIPTED_MODEL,
            "OFFLINE_SCRIPTED_FIXTURE_NOT_LIVE_MODEL_QUALITY",
            decision,
        )

    def propose(self, **kwargs: Any) -> Any:
        from foundation.v3.engineering_workflow import (
            ModelInvestigationProposal,
            ModelProposalError,
            ProposedEdit,
        )

        for raw in kwargs.get("evidence_files") or []:
            if not isinstance(raw, dict) or not raw.get("path"):
                continue
            if str(raw.get("path")) != "calculator.py":
                continue
            content = str(raw.get("content") or "")
            if "return a + b" not in content:
                continue
            fixed = content.replace("return a + b", "return a * b", 1)
            return ModelInvestigationProposal(
                root_cause="Offline scripted fixture detected addition where multiplication is expected.",
                explanation="calculator.py returns a + b for multiply(a, b); replace with a * b.",
                confidence=1.0,
                edits=[ProposedEdit(path="calculator.py", action="modify", content=fixed)],
            )
        raise ModelProposalError(
            "Offline scripted fixture found no matching calculator fixture content in pinned evidence."
        )


def make_workflow_proposer_factory(
    config: WorkflowProposerConfig, *, credential_resolver: Callable[[Any, str, str], str | None] | None = None
) -> Callable[..., Any]:
    """Production proposer factory used by normal application composition."""

    def factory(**kwargs: Any) -> Any:
        decision = evaluate_proposer_authorization(
            kwargs["db"],
            workspace_id=kwargs["workspace_id"],
            project_id=kwargs["project_id"],
            actor_id=kwargs["actor_id"],
            actor_role=kwargs["actor_role"],
            mode=config.mode,
            config=config,
            credential_resolver=credential_resolver,
        )
        public_decision = _public_decision(decision)
        permission = decision["proposal_permission"]
        if not permission["allowed"]:
            raise ProposerAuthorizationError(
                "Workspace membership is required to request an engineering proposal.",
                code="MODEL_NOT_AUTHORIZED",
                decision=public_decision,
            )
        if config.mode == "disabled":
            raise RuntimeError(
                "No workflow proposer mode is configured; propose permission was evaluated but no adapter is enabled."
            )
        if config.mode == "offline_deterministic":
            return OfflineDeterministicProposer(decision)
        if config.mode == "offline_scripted_fixture":
            return OfflineScriptedFixtureProposer(decision)
        live = decision["live_provider_authorization"]
        if not live.get("allowed"):
            raise ProposerAuthorizationError(
                f"Live model provider use is not authorized: {live.get('reason')}.",
                code=str(live.get("reason") or "MODEL_NOT_AUTHORIZED"),
                decision=public_decision,
            )
        from foundation.v3.engineering_workflow import GatewayEngineeringModel

        try:
            model = GatewayEngineeringModel(
                provider=str(config.live_provider),
                model=str(config.live_model),
                api_key=decision.get("_resolved_key"),
                authorize_live_model=True,
                max_cost_usd=float(config.live_max_cost_usd),
                verified_zero_cost=bool(config.live_verified_zero_cost),
            )
        except (ValueError, PermissionError) as exc:
            raise ProposerAuthorizationError(
                f"Live model configuration failed closed: {type(exc).__name__}.",
                code="LIVE_MODEL_CONFIGURATION_INVALID",
                decision=public_decision,
            ) from None
        model.authorization_decision = public_decision
        return model

    return factory
