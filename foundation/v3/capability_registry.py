from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MATURITY_LEVELS = {
    "T0": "Known",
    "T1": "Researchable",
    "T2": "Configurable",
    "T3": "Connected",
    "T4": "Executable",
    "T5": "Verified",
    "T6": "Autonomous",
}

MaturityLevel = Literal["T0", "T1", "T2", "T3", "T4", "T5", "T6"]
Mechanism = Literal["native_api", "mcp", "cli", "ssh", "browser", "agent_sdk"]


class CapabilityManifest(BaseModel):
    capability_id: str
    technology: str
    mechanism: Mechanism
    maturity: MaturityLevel
    mutates_state: bool = False
    risk_level: str = "R0"
    max_autonomy: str = "L0"
    required_permissions: list[str] = Field(default_factory=list)
    supports_dry_run: bool = True
    verification_strategy: str = "read_back_evidence"


class UniversalCapabilityRegistry:
    """Extensible registry tracking operation-level maturity across integration mechanisms."""

    def __init__(self) -> None:
        self._items: dict[str, CapabilityManifest] = {}

    def register(self, manifest: CapabilityManifest) -> None:
        self._items[manifest.capability_id] = manifest

    def get(self, capability_id: str) -> CapabilityManifest | None:
        return self._items.get(capability_id)

    def list_all(self, *, technology: str | None = None, min_maturity: MaturityLevel | None = None) -> list[CapabilityManifest]:
        order = ["T0", "T1", "T2", "T3", "T4", "T5", "T6"]
        min_idx = order.index(min_maturity) if min_maturity else 0
        out = []
        for item in self._items.values():
            if technology and item.technology != technology:
                continue
            if order.index(item.maturity) < min_idx:
                continue
            out.append(item)
        return out

    def discover_compact(
        self,
        query: str = "",
        *,
        technology: str | None = None,
        authorized_capabilities: set[str] | None = None,
        revoked_capabilities: set[str] | None = None,
        limit: int = 15,
    ) -> list[dict[str, object]]:
        """Compact, authorization-aware capability discovery (ADR-05)."""
        q = query.strip().lower()
        revoked = revoked_capabilities or set()
        results: list[dict[str, object]] = []
        for item in self._items.values():
            if item.capability_id in revoked:
                continue
            if authorized_capabilities is not None and item.capability_id not in authorized_capabilities:
                continue
            if technology and item.technology != technology:
                continue
            if q and q not in item.capability_id.lower() and q not in item.technology.lower():
                continue
            results.append({
                "capability_id": item.capability_id,
                "technology": item.technology,
                "mechanism": item.mechanism,
                "maturity": item.maturity,
                "mutates_state": item.mutates_state,
                "risk_level": item.risk_level,
            })
            if len(results) >= limit:
                break
        return results

    def inspect_schema(
        self,
        capability_id: str,
        *,
        authorized_capabilities: set[str] | None = None,
        revoked_capabilities: set[str] | None = None,
    ) -> CapabilityManifest:
        """On-demand schema lookup bound to current authorization & revocation state."""
        if revoked_capabilities and capability_id in revoked_capabilities:
            raise PermissionError(f"Capability '{capability_id}' is revoked.")
        if authorized_capabilities is not None and capability_id not in authorized_capabilities:
            raise PermissionError(f"Capability '{capability_id}' is not authorized.")
        item = self._items.get(capability_id)
        if item is None:
            raise KeyError(f"Capability '{capability_id}' not found.")
        return item


def build_default_capability_registry() -> UniversalCapabilityRegistry:
    reg = UniversalCapabilityRegistry()
    seeds = [
        CapabilityManifest(capability_id="mercurivops.repository.read", technology="github", mechanism="native_api", maturity="T5", risk_level="R0", max_autonomy="L0"),
        CapabilityManifest(capability_id="mercurivops.github.branch_pr", technology="github", mechanism="native_api", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["contents:write", "pull_requests:write"]),
        CapabilityManifest(capability_id="mercurivops.local_dir.read", technology="local_agent", mechanism="cli", maturity="T4", risk_level="R0", max_autonomy="L0", required_permissions=["directory_grant"]),
        CapabilityManifest(capability_id="jenkins.pipeline.generate", technology="jenkins", mechanism="cli", maturity="T2", risk_level="R1", max_autonomy="L1"),
        CapabilityManifest(capability_id="jenkins.jobs.trigger", technology="jenkins", mechanism="native_api", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2"),
        CapabilityManifest(capability_id="gitlab.pipeline.inspect", technology="gitlab", mechanism="native_api", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["read_api"]),
        CapabilityManifest(capability_id="gitlab.pipeline.run", technology="gitlab", mechanism="native_api", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["api"]),
        CapabilityManifest(capability_id="azure.build.inspect", technology="azure_devops", mechanism="native_api", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["vso.build"]),
        CapabilityManifest(capability_id="azure.pipeline.run", technology="azure_devops", mechanism="native_api", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["vso.build_execute"]),
        CapabilityManifest(capability_id="container.dockerfile.audit", technology="docker", mechanism="cli", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["container:read"]),
        CapabilityManifest(capability_id="container.image.build", technology="docker", mechanism="cli", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["container:write"]),
        CapabilityManifest(capability_id="container.image.push", technology="docker", mechanism="cli", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["container:write"]),
        CapabilityManifest(capability_id="tools.environment.inspect", technology="local_agent", mechanism="cli", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["device:read"]),
        CapabilityManifest(capability_id="tools.requirements.discover", technology="local_agent", mechanism="cli", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["repo:read"]),
        CapabilityManifest(capability_id="tools.install.execute", technology="local_agent", mechanism="cli", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["device:install_user_scoped"]),
        CapabilityManifest(capability_id="ssh.environment.discover", technology="ssh", mechanism="ssh", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["ssh:read"]),
        CapabilityManifest(capability_id="ssh.file.read", technology="ssh", mechanism="ssh", maturity="T5", risk_level="R0", max_autonomy="L0", required_permissions=["ssh:read"]),
        CapabilityManifest(capability_id="ssh.file.write", technology="ssh", mechanism="ssh", maturity="T4", mutates_state=True, risk_level="R2", max_autonomy="L2", required_permissions=["ssh:write"]),
        CapabilityManifest(capability_id="iac.plan.create", technology="opentofu", mechanism="cli", maturity="T4", mutates_state=False, risk_level="R1", max_autonomy="L1", required_permissions=["iac:read"]),
        CapabilityManifest(capability_id="iac.plan.apply", technology="opentofu", mechanism="cli", maturity="T4", mutates_state=True, risk_level="R3", max_autonomy="L2", required_permissions=["iac:write"]),
        CapabilityManifest(capability_id="ansible.playbook.run", technology="ansible", mechanism="cli", maturity="T4", mutates_state=True, risk_level="R3", max_autonomy="L2", required_permissions=["iac:write"]),
        CapabilityManifest(capability_id="opentofu.plan.generate", technology="opentofu", mechanism="cli", maturity="T2", risk_level="R1", max_autonomy="L1"),
        CapabilityManifest(capability_id="kubernetes.manifest.generate", technology="kubernetes", mechanism="cli", maturity="T2", risk_level="R1", max_autonomy="L1"),
        CapabilityManifest(capability_id="mcp.server.discover", technology="mcp", mechanism="mcp", maturity="T2", risk_level="R0", max_autonomy="L1"),
        CapabilityManifest(capability_id="ssh.remote.inspect", technology="ssh", mechanism="ssh", maturity="T0", risk_level="R1", max_autonomy="L1"),
        CapabilityManifest(capability_id="browser.playwright.operate", technology="playwright", mechanism="browser", maturity="T0", mutates_state=True, risk_level="R2", max_autonomy="L2"),
    ]
    for s in seeds:
        reg.register(s)
    return reg
