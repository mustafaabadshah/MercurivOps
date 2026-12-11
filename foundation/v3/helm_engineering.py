"""Helm chart engineering: inspection, validation, generation and release planning.

Static engineering is always available; actual Helm lint/render remains a distinct, gated
category and is reported as NOT_RUN when no authorized Helm executable is present.
"""

from hashlib import sha256
from typing import Literal

from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

PROVIDER = "helm"
INSPECT = "helm.chart.inspect"
GENERATE = "helm.chart.generate"
VALIDATE = "helm.chart.validate"
PLAN = "helm.release.plan"
VALID_NAME = r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]"


def _canonical(value: dict) -> str:
    return sha256(json_dumps_sorted(value).encode()).hexdigest()


def json_dumps_sorted(value) -> str:
    import json
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class HelmChartRequest(Contract):
    name: str = Field(pattern=f"^{VALID_NAME}$")
    version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")


class HelmChartEvidence(Contract):
    name: str
    version: str
    values: dict = Field(default_factory=dict)
    templates: list[str] = Field(default_factory=list)
    source_digest: str


class HelmReleasePlan(Contract):
    release_name: str
    namespace: str = Field(pattern=f"^{VALID_NAME}$")
    chart_name: str
    chart_version: str
    values_revision: str
    target_resources: list[str] = Field(default_factory=list)
    validation_status: Literal["STATIC_VALIDATION", "ACTUAL_HELM_RENDER", "NOT_RUN"] = "STATIC_VALIDATION"
    unsupported: list[str] = Field(default_factory=list)


def inspect_chart(chart: dict) -> HelmChartEvidence:
    """Build reviewed chart evidence from an already-parsed chart structure."""
    name = chart.get("name")
    version = chart.get("version")
    if not isinstance(name, str) or not isinstance(version, str):
        raise ValueError("A chart name and version are required.")
    values = chart.get("values", {}) if isinstance(chart.get("values"), dict) else {}
    templates = sorted(chart["templates"]) if isinstance(chart.get("templates"), list) else []
    return HelmChartEvidence(name=name, version=version, values=values, templates=templates,
                             source_digest=_canonical(chart))


def generate_chart(requirements: dict) -> HelmChartEvidence:
    """Generate a minimal supported Deployment + Service chart from reviewed requirements."""
    name = requirements.get("name")
    if not isinstance(name, str):
        raise ValueError("A chart name is required.")
    version = requirements.get("version", "0.1.0")
    replicas = requirements.get("replicas", 1)
    port = requirements.get("port")
    image = requirements.get("image")
    values = {"replicaCount": replicas}
    templates = ["templates/deployment.yaml"]
    if port is not None or image is not None:
        values.update({k: v for k, v in (("service", {"port": port}), ("image", {"repository": image})) if v is not None})
        templates = ["templates/deployment.yaml", "templates/service.yaml"]
    return HelmChartEvidence(name=name, version=version, values=values, templates=sorted(templates),
                             source_digest=_canonical({"name": name, "version": version, "values": values}))


def validate_chart(evidence: HelmChartEvidence) -> list[str]:
    problems = []
    if "templates/deployment.yaml" in evidence.templates and not evidence.values:
        problems.append("The Deployment template has no reviewed values.")
    return problems


def release_plan(evidence: HelmChartEvidence, *, release_name: str, namespace: str) -> HelmReleasePlan:
    return HelmReleasePlan(
        release_name=release_name, namespace=namespace, chart_name=evidence.name, chart_version=evidence.version,
        values_revision=_canonical(evidence.values), target_resources=evidence.templates,
        validation_status="STATIC_VALIDATION",
        unsupported=["helm_install", "helm_upgrade", "helm_rollback", "helm_uninstall"],
    )


def register_helm(registry):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Helm chart engineering", technology="helm",
        provider=PROVIDER, category="application_packaging",         mechanism="internal_service",
        description="Inspect, generate and validate Helm charts and prepare reviewed release plans.",
        environments=("control_plane",), authentication_methods=("reviewed_helm",),
        minimum_compatibility="Helm chart v2 structure", maturity="T3", trust="first_party",
    )

    def handler(kind):
        def invoke(arguments, _context):
            if kind == "inspect":
                return inspect_chart(arguments)
            if kind == "generate":
                return generate_chart(arguments)
            if kind == "validate":
                return validate_chart(arguments)
            raise PermissionError("Unsupported Helm operation.")
        return invoke

    operations = tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=name, environment="control_plane",
            required_permissions=("artifact:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=8192, verification="Chart structure, values and digest", maturity="T3",
        ), arguments, result, handler(kind),
    ) for capability, name, kind, arguments, result in (
        (INSPECT, "Inspect a Helm chart", "inspect", HelmChartRequest, HelmChartEvidence),
        (GENERATE, "Generate a reviewed Helm chart", "generate", HelmChartRequest, HelmChartEvidence),
        (VALIDATE, "Validate a Helm chart", "validate", HelmChartRequest, HelmChartEvidence),
    ))
    registry.register(definition, operations)
