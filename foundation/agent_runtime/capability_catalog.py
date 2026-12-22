"""Authoritative merged capability catalog for discovery, API and progressive tools.

Sources are merged with explicit attribution:
* seed capability registry (foundation/v3/capability_registry.py)
* scoped connector read offers (contract operations)
* reviewed MCP manifest operations (connector definitions / extras)
* managed Composio capabilities and connection/grant status
* P7 deterministic CI investigation workflow capability
* model/tool readiness contract

Discovery is advisory. Every execution boundary revalidates authorization.
"""
from __future__ import annotations

import re
from typing import Any


def _domain_for_technology(tech: str) -> str:
    t = (tech or "").lower()
    if t in {"github", "git", "gitlab", "azure_devops"}:
        return "source_control"
    if t in {"jenkins", "cicd", "ci"}:
        return "ci_cd"
    if t in {"docker", "kubernetes", "opentofu", "ansible", "iac"}:
        return "infrastructure"
    if t in {"ssh", "local_agent", "playwright", "browser"}:
        return "environment"
    if t == "mcp":
        return "extensions"
    return t or "platform"


def _specialist_for_capability(cap_id: str, domain: str = "", kind: str = "") -> str:
    cid = (cap_id or "").lower()
    dom = (domain or "").lower()
    if "verify" in cid or "verification" in cid:
        return "independent_verifier"
    if "ci." in cid or "ci_" in cid or "workflow" in kind.lower() or dom == "ci_cd":
        return "cicd_engineer"
    if cid.startswith("mercurivops.github") or dom == "source_control" or "composio.github" in cid:
        return "github_ops"
    if "plan" in cid or "architecture" in cid or "pipeline" in cid or "cost" in cid:
        return "solution_architect"
    if dom in {"environment", "extensions"}:
        return "repository_intelligence"
    return "repository_intelligence"


def _tool_for_capability(cap_id: str, *, kind: str = "", mutates: bool = False) -> str:
    cid = (cap_id or "").lower()
    if cid.startswith("composio."):
        return "invoke_managed_tool"
    if "verify" in cid:
        return "verify_task_evidence"
    if "investigate" in cid or "workflow" in cid:
        return "run_ci_investigation_workflow"
    if cid in {"mercurivops.repository.read"} or cid.startswith("mercurivops.repository"):
        return "retrieve_repository_evidence"
    if mutates and "github" in cid:
        return "execute_governed_plan_step"
    if "plan" in cid:
        return "draft_governed_plan"
    if "pipeline" in cid or "architecture" in cid or "cost" in cid:
        return "synthesize_pipeline_options"
    if "environment" in cid or "local" in cid:
        return "discover_local_environment"
    if kind == "connector_operation":
        return "invoke_connector_read"
    return "discover_capabilities"


def normalize_capability_entry(
    *,
    capability_id: str,
    label: str | None = None,
    domain: str = "",
    kind: str = "capability",
    technology: str = "",
    mechanism: str = "native_api",
    maturity: str = "T2",
    risk: str = "R0",
    mutates_state: bool = False,
    approval_required: bool | None = None,
    availability: str = "AVAILABLE_ADVISORY",
    auth_status: str = "not_required",
    grant_status: str = "not_required",
    governing_tool: str | None = None,
    governing_specialist: str | None = None,
    evidence_source: str = "unknown",
    source: str | None = None,
    description: str = "",
    **extra: Any,
) -> dict[str, Any]:
    cid = str(capability_id)
    dom = domain or _domain_for_technology(technology)
    entry = {
        "id": cid,
        "capability_id": cid,
        "label": label or cid.replace(".", " ").replace("_", " ").strip().title(),
        "domain": dom,
        "kind": kind,
        "technology": technology or dom,
        "mechanism": mechanism,
        "maturity": maturity,
        "risk": risk,
        "risk_level": risk,
        "mutates_state": bool(mutates_state),
        "approval_required": bool(approval_required if approval_required is not None else mutates_state or risk in {"R2", "R3", "R4"}),
        "availability": availability,
        "auth_status": auth_status,
        "grant_status": grant_status,
        "governing_tool": governing_tool or _tool_for_capability(cid, kind=kind, mutates=mutates_state),
        "governing_specialist": governing_specialist or _specialist_for_capability(cid, dom, kind),
        "evidence_source": evidence_source,
        "source": source or evidence_source,
        "description": (description or "")[:400],
    }
    for key, value in extra.items():
        if key not in entry:
            entry[key] = value
    return entry


def _managed_status_to_availability(status: str) -> tuple[str, str, str]:
    s = (status or "").strip().lower()
    if s in {"connected", "ready", "available"}:
        return "AVAILABLE", "connected", "granted"
    if s in {"grant_required", "resource_grant_required", "needs_grant"}:
        return "RESOURCE_GRANT_REQUIRED", "connected", "required"
    if s in {"auth_required", "account_selection_required", "reauth_required"}:
        return "AUTH_REQUIRED", "required", "required"
    if s in {"revoked", "disabled"}:
        return "REVOKED", "revoked", "revoked"
    return "UNAVAILABLE", "unknown", "unknown"


def build_runtime_catalog(
    ctx: Any,
    *,
    technology: str = "",
    query: str = "",
    limit: int | None = None,
    include_excluded: bool = False,
) -> list[dict[str, Any]]:
    """Build the merged authorization-aware catalog for a live runtime context."""
    filt_tech = (technology or "").strip().lower()
    q = (query or "").strip().lower()
    revoked = set(getattr(ctx, "revoked_capabilities", None) or set())
    authorized = getattr(ctx, "authorized_capabilities", None)
    entries: list[dict[str, Any]] = []

    # 1. Seed capability registry
    registry = getattr(ctx, "capability_registry", None)
    if registry is None:
        from foundation.v3.capability_registry import build_default_capability_registry

        registry = build_default_capability_registry()
    try:
        seeds = registry.list_all()
    except Exception:  # pragma: no cover - registry shape fallback
        seeds = []
    for item in seeds:
        cid = item.capability_id
        excluded = ctx.is_excluded(capability_id=cid, connector_id=cid.split(".", 1)[0])
        if excluded and not include_excluded:
            continue
        if cid in revoked:
            availability = "REVOKED"
        elif authorized is not None and cid not in authorized:
            availability = "NOT_AUTHORIZED"
        elif item.mutates_state:
            availability = "REQUIRES_APPROVAL"
        else:
            availability = "AVAILABLE_ADVISORY"
        entries.append(
            normalize_capability_entry(
                capability_id=cid,
                domain=_domain_for_technology(item.technology),
                kind="capability",
                technology=item.technology,
                mechanism=item.mechanism,
                maturity=item.maturity,
                risk=item.risk_level,
                mutates_state=item.mutates_state,
                availability=availability,
                evidence_source="seed_registry:foundation/v3/capability_registry.py",
                source="seed_registry",
                permissions=list(getattr(item, "required_permissions", []) or []),
            )
        )

    # 2. Scoped connector read offers
    for cap_id, offer in (getattr(ctx, "connector_reads", None) or {}).items():
        try:
            contract = offer.operation.contract
            available = bool(offer.available())
        except Exception:  # pragma: no cover - defensive
            continue
        if ctx.is_excluded(capability_id=cap_id, connector_id=getattr(contract, "connector_id", None)) and not include_excluded:
            continue
        if cap_id in revoked:
            availability = "REVOKED"
        elif authorized is not None and cap_id not in authorized:
            availability = "NOT_AUTHORIZED"
        elif contract.mutates_state:
            availability = "REQUIRES_APPROVAL" if available else "UNAVAILABLE"
        else:
            availability = "AVAILABLE" if available else "UNAVAILABLE"
        entries.append(
            normalize_capability_entry(
                capability_id=cap_id,
                label=contract.name,
                domain=_domain_for_technology(getattr(contract, "connector_id", "")),
                kind="connector_operation",
                technology=getattr(contract, "connector_id", ""),
                mechanism="connector",
                maturity=contract.maturity,
                risk=contract.risk,
                mutates_state=contract.mutates_state,
                approval_required=contract.approval != "none" or contract.mutates_state,
                availability=availability,
                auth_status="connected" if available else "unavailable",
                grant_status="granted" if available else "unavailable",
                governing_tool="invoke_connector_read" if not contract.mutates_state else "propose_connector_mutation",
                evidence_source=f"connector:{contract.connector_id}@{contract.schema_version}",
                source="connector_offer",
                connector_id=contract.connector_id,
                instance_id=getattr(offer, "instance_id", None),
                tool_key=getattr(offer, "tool_key", None),
                description=contract.name,
            )
        )

    # 3. Extra catalog entries supplied by the context factory (MCP manifests etc.)
    for raw in (getattr(ctx, "catalog_extra", None) or []):
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("id") or raw.get("capability_id") or "")
        if not cid:
            continue
        if ctx.is_excluded(capability_id=cid, connector_id=raw.get("connector_id") or cid.split(".", 1)[0]) and not include_excluded:
            continue
        if cid in revoked:
            raw = {**raw, "availability": "REVOKED"}
        entries.append(normalize_capability_entry(**{**raw, "capability_id": cid}))

    # 4. Managed Composio capabilities + connection/grant status
    managed_discovery_fn = getattr(ctx, "managed_discovery_fn", None)
    if managed_discovery_fn is not None:
        try:
            managed_items = managed_discovery_fn(filt_tech) or []
        except Exception:  # pragma: no cover - discovery must not crash turn
            managed_items = []
        for raw in managed_items:
            if not isinstance(raw, dict):
                continue
            cid = str(raw.get("capability_id") or raw.get("id") or "")
            if not cid or ctx.is_excluded(capability_id=cid, connector_id=raw.get("toolkit") or "github"):
                continue
            availability, auth_status, grant_status = _managed_status_to_availability(str(raw.get("status") or ""))
            entries.append(
                normalize_capability_entry(
                    capability_id=cid,
                    label=raw.get("label") or str(raw.get("tool_slug") or cid).replace("_", " ").title(),
                    domain="source_control",
                    kind="managed_tool",
                    technology=str(raw.get("technology") or raw.get("toolkit") or "github"),
                    mechanism=str(raw.get("mechanism") or "composio_managed"),
                    maturity="T4",
                    risk="R0",
                    mutates_state=bool(raw.get("mutates_state", False)),
                    approval_required=False,
                    availability=availability,
                    auth_status=auth_status,
                    grant_status=grant_status,
                    governing_tool="invoke_managed_tool",
                    governing_specialist="github_ops",
                    evidence_source="composio_managed:managed_discovery_for_user",
                    source="composio_managed",
                    toolkit=raw.get("toolkit") or "github",
                    tool_slug=raw.get("tool_slug"),
                    status=raw.get("status"),
                )
            )

    # 5. P7 deterministic CI investigation workflow capability
    workflow_available = getattr(ctx, "ci_investigation_fn", None) is not None
    has_project = bool(getattr(ctx, "workflow_project_id", None) or getattr(ctx, "project_id", None))
    if workflow_available and has_project:
        ci_availability = "AVAILABLE"
    elif workflow_available:
        ci_availability = "PROJECT_CONTEXT_REQUIRED"
    else:
        ci_availability = "UNAVAILABLE"
    entries.append(
        normalize_capability_entry(
            capability_id="mercurivops.ci.investigate",
            label="P7 CI failure investigation workflow",
            domain="ci_cd",
            kind="workflow",
            technology="github",
            mechanism="internal_service",
            maturity="T5",
            risk="R0",
            mutates_state=False,
            approval_required=True,
            availability=ci_availability,
            auth_status="managed_or_native",
            grant_status="revalidated_at_execution",
            governing_tool="run_ci_investigation_workflow",
            governing_specialist="cicd_engineer",
            evidence_source="p7:foundation/v3/workflow_integration.py",
            source="p7_workflow",
            decision_only_approval=True,
            write_execution_enabled=False,
            description=(
                "Deterministic CI failure investigation using the six-tool managed GitHub read "
                "allowlist, evidence-backed diagnosis, isolated validation and decision-only approval."
            ),
        )
    )
    entries.append(
        normalize_capability_entry(
            capability_id="mercurivops.verification.evidence",
            label="Task-specific evidence verification",
            domain="verification",
            kind="verification",
            technology="platform",
            mechanism="internal_service",
            maturity="T5",
            risk="R0",
            mutates_state=False,
            approval_required=False,
            availability="AVAILABLE" if getattr(ctx, "task_contract", None) or getattr(ctx, "workflow_results", None) else "AVAILABLE_ADVISORY",
            governing_tool="verify_task_evidence",
            governing_specialist="independent_verifier",
            evidence_source="foundation/agent_runtime/verification.py",
            source="verification_service",
            description="Verify claims against persisted tool receipts and workflow evidence.",
        )
    )

    # 6. Model/tool readiness capability
    model_identity = getattr(ctx, "model_identity", None) or {}
    if isinstance(model_identity, dict) and model_identity:
        agent_ready = bool(model_identity.get("agent_ready"))
        entries.append(
            normalize_capability_entry(
                capability_id="mercurivops.model.readiness",
                label="Model/tool readiness",
                domain="platform",
                kind="readiness",
                technology="platform",
                mechanism="internal_service",
                maturity="T5" if agent_ready else "T2",
                risk="R0",
                mutates_state=False,
                approval_required=False,
                availability="AVAILABLE" if agent_ready else "UNAVAILABLE",
                evidence_source="model_resolution:/model/readiness",
                source="model_readiness",
                state=model_identity.get("state"),
                tool_calling=bool(model_identity.get("tool_calling")),
                agent_ready=agent_ready,
                model_mode=getattr(ctx, "model_mode", "unknown"),
            )
        )

    # Filter by technology and query
    def matches(entry: dict[str, Any]) -> bool:
        tech_values = {
            str(entry.get("technology", "")).lower(),
            str(entry.get("domain", "")).lower(),
            str(entry.get("toolkit", "")).lower(),
        }
        if filt_tech and filt_tech not in tech_values and not any(filt_tech in value for value in tech_values if value):
            return False
        if q:
            hay = f"{entry.get('id')} {entry.get('label')} {entry.get('domain')} {entry.get('technology')} {entry.get('toolkit')} {entry.get('description')} {entry.get('governing_tool')} {entry.get('governing_specialist')}".lower()
            if q not in hay and not (set(re.findall(r"[a-z0-9]+", q)) & set(re.findall(r"[a-z0-9]+", hay))):
                return False
        return True

    filtered = [entry for entry in entries if matches(entry)]

    # Deduplicate stable IDs, preferring richer/more available records but merging source attribution.
    merged: dict[str, dict[str, Any]] = {}
    for entry in filtered:
        key = entry["id"]
        prior = merged.get(key)
        if prior is None:
            entry = dict(entry)
            entry["sources"] = [entry.get("source") or entry.get("evidence_source")]
            merged[key] = entry
        else:
            sources = list(prior.get("sources") or [])
            src = entry.get("source") or entry.get("evidence_source")
            if src and src not in sources:
                sources.append(src)
            prior["sources"] = sources
            prior["source"] = ",".join(str(s) for s in sources if s)
    ordered = list(merged.values())
    if q:
        tokens = set(re.findall(r"[a-z0-9]+", q))
        ordered.sort(
            key=lambda e: (
                -(len(tokens & set(re.findall(r"[a-z0-9]+", f"{e.get('id')} {e.get('label')} {e.get('description')} {e.get('governing_tool')}".lower())))),
                e.get("id", ""),
            )
        )
    if limit is not None:
        ordered = ordered[: max(0, int(limit))]
    return ordered


def build_workspace_catalog(
    *,
    db: Any = None,
    workspace_id: str,
    actor_id: str | None = None,
    managed_items: list[dict[str, Any]] | None = None,
    connector_definitions: list[dict[str, Any]] | None = None,
    model_resolution: dict[str, Any] | None = None,
    include_p7: bool = True,
) -> list[dict[str, Any]]:
    """API/UI catalog builder that merges seed + connectors + managed + reviewed MCP + readiness."""
    from foundation.v3.capability_registry import build_default_capability_registry

    entries: list[dict[str, Any]] = []
    registry = build_default_capability_registry()
    for item in registry.list_all():
        entries.append(
            normalize_capability_entry(
                capability_id=item.capability_id,
                domain=_domain_for_technology(item.technology),
                kind="capability",
                technology=item.technology,
                mechanism=item.mechanism,
                maturity=item.maturity,
                risk=item.risk_level,
                mutates_state=item.mutates_state,
                availability="REQUIRES_APPROVAL" if item.mutates_state else "AVAILABLE_ADVISORY",
                evidence_source="seed_registry:foundation/v3/capability_registry.py",
                source="seed_registry",
            )
        )
    for raw in connector_definitions or []:
        if not isinstance(raw, dict):
            continue
        definition = raw.get("definition") if isinstance(raw.get("definition"), dict) else raw
        connector_id = definition.get("connector_id") or raw.get("connector_id")
        for op in definition.get("operations", []) if isinstance(definition.get("operations"), list) else []:
            if not isinstance(op, dict):
                continue
            cid = op.get("capability_id")
            if not cid:
                continue
            entries.append(
                normalize_capability_entry(
                    capability_id=cid,
                    label=op.get("name") or cid,
                    domain=_domain_for_technology(connector_id or ""),
                    kind="connector_operation",
                    technology=connector_id or "",
                    mechanism=definition.get("mechanism") or "connector",
                    maturity=op.get("maturity") or definition.get("maturity") or "T2",
                    risk=op.get("risk") or "R0",
                    mutates_state=bool(op.get("mutates_state")),
                    approval_required=op.get("approval") != "none" or bool(op.get("mutates_state")),
                    availability="AVAILABLE_ADVISORY",
                    evidence_source=f"connector_manifest:{connector_id}@{definition.get('version', '')}",
                    source="connector_manifest",
                    reviewed_mcp=bool(definition.get("reviewed_mcp")),
                )
            )
    for raw in managed_items or []:
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("capability_id") or raw.get("id") or "")
        if not cid:
            continue
        availability, auth_status, grant_status = _managed_status_to_availability(str(raw.get("status") or ""))
        entries.append(
            normalize_capability_entry(
                capability_id=cid,
                label=raw.get("label") or str(raw.get("tool_slug") or cid).replace("_", " ").title(),
                domain="source_control",
                kind="managed_tool",
                technology=str(raw.get("technology") or raw.get("toolkit") or "github"),
                mechanism=str(raw.get("mechanism") or "composio_managed"),
                maturity="T4",
                risk="R0",
                mutates_state=bool(raw.get("mutates_state", False)),
                approval_required=False,
                availability=availability,
                auth_status=auth_status,
                grant_status=grant_status,
                governing_tool="invoke_managed_tool",
                governing_specialist="github_ops",
                evidence_source="composio_managed:managed_discovery_for_user",
                source="composio_managed",
                toolkit=raw.get("toolkit") or "github",
                tool_slug=raw.get("tool_slug"),
                status=raw.get("status"),
            )
        )
    if include_p7:
        entries.append(
            normalize_capability_entry(
                capability_id="mercurivops.ci.investigate",
                label="P7 CI failure investigation workflow",
                domain="ci_cd",
                kind="workflow",
                technology="github",
                mechanism="internal_service",
                maturity="T5",
                risk="R0",
                mutates_state=False,
                approval_required=True,
                availability="AVAILABLE",
                governing_tool="run_ci_investigation_workflow",
                governing_specialist="cicd_engineer",
                evidence_source="p7:foundation/v3/workflow_integration.py",
                source="p7_workflow",
                decision_only_approval=True,
                write_execution_enabled=False,
                description="Deterministic P7 CI investigation workflow (decision-only approval, no writes).",
            )
        )
    if model_resolution:
        ready = bool(model_resolution.get("agent_ready"))
        entries.append(
            normalize_capability_entry(
                capability_id="mercurivops.model.readiness",
                label="Model/tool readiness",
                domain="platform",
                kind="readiness",
                technology="platform",
                mechanism="internal_service",
                maturity="T5" if ready else "T2",
                risk="R0",
                mutates_state=False,
                approval_required=False,
                availability="AVAILABLE" if ready else "UNAVAILABLE",
                evidence_source="model_resolution:/model/readiness",
                source="model_readiness",
                state=model_resolution.get("state"),
                tool_calling=bool(model_resolution.get("tool_calling")),
                agent_ready=ready,
            )
        )
    merged: dict[str, dict[str, Any]] = {}
    for entry in entries:
        key = entry["id"]
        if key not in merged:
            entry = dict(entry)
            entry["sources"] = [entry.get("source") or entry.get("evidence_source")]
            merged[key] = entry
        else:
            prior = merged[key]
            src = entry.get("source") or entry.get("evidence_source")
            if src and src not in prior["sources"]:
                prior["sources"].append(src)
    return list(merged.values())
