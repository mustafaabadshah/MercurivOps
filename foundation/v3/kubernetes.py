"""Exact-scope Kubernetes API contracts for M60: identity, inspection and governed restart."""

import json
import re
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

PROVIDER = "kubernetes"
CLUSTER = r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]"
NAMESPACE = r"[a-z][a-z0-9-]{0,62}[a-z0-9]"
NAME = r"[a-z][a-z0-9.-]{0,252}[a-z0-9]"
READ_CAPABILITIES = {
    "deployment": "kubernetes.workload.deployment.inspect",
    "pod": "kubernetes.workload.pod.inspect",
    "service": "kubernetes.workload.service.inspect",
}
DIAGNOSE = "kubernetes.workload.diagnose"
RESOURCE_PATHS = {
    "deployment": "deployments",
    "pod": "pods",
    "service": "services",
}
BASES = {"deployment": "apis/apps/v1", "pod": "api/v1", "service": "api/v1"}


class KubeIdentity(Contract):
    cluster_id: str = Field(pattern=f"^{CLUSTER}$")
    api_server: str = Field(pattern=r"^https://[a-z0-9.-]+(:\d{1,5})?$", max_length=256)
    namespace: str = Field(pattern=f"^{NAMESPACE}$")
    auth: Literal["token", "client_cert"] = "token"
    credential_ref: str = Field(min_length=1, max_length=128)
    ca_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def resource_kind(path: str) -> str:
    for kind, plural in RESOURCE_PATHS.items():
        if re.fullmatch(rf"^namespaces/{NAMESPACE}/{plural}/{NAME}$", path):
            return kind
    raise ValueError("Use the exact canonical Kubernetes resource path.")


def resource_parts(path: str) -> dict[str, str]:
    kind = resource_kind(path)
    pieces = path.split("/")
    return {"kind": kind, "namespace": pieces[1], "name": pieces[3]}


def kube_resource_key(identity: KubeIdentity, kind: str, name: str) -> str:
    if kind not in RESOURCE_PATHS:
        raise ValueError("Unsupported Kubernetes resource kind.")
    return f"kube:{identity.cluster_id}:namespaces/{identity.namespace}/{kind}/{name}"


class KubeResourceRequest(Contract):
    resource_path: str = Field(max_length=512)

    @classmethod
    def validate_path(cls, value: str) -> str:
        if not value.isascii():
            raise ValueError("Kubernetes resource path must be ASCII.")
        resource_kind(value.lower())
        return value.lower()


class KubeResourceEvidence(Contract):
    resource_path: str
    kind: Literal["deployment", "pod", "service", "events"]
    uid: str | None = Field(default=None, pattern=r"^[0-9a-f-]{36}$")
    namespace: str
    name: str
    resource_version: str | None = None
    generation: int | None = None
    observed_generation: int | None = None
    replicas: int | None = None
    ready_replicas: int | None = None
    available_replicas: int | None = None
    conditions: tuple[str, ...] = ()
    phase: str | None = None
    restart_count: int | None = None
    container_statuses: tuple[str, ...] = ()
    restart_marker: str | None = None
    events: tuple[str, ...] = ()


class KubeRestartCheckpoint(Contract):
    connection_id: str
    identity: KubeIdentity
    resource: KubeResourceRequest
    uid: str
    marker: str
    accepted_generation: int | None = None
    observed_generation: int | None = None
    observed_marker: bool = False
    rollout_deadline: int
    next_probe_at: int
    outcome: Literal["awaiting_evidence", "restart_observed", "reconciliation_required"] = "awaiting_evidence"


class KubeDiagnosis(Contract):
    resource_path: str
    uid: str | None = None
    observed_evidence: tuple[str, ...] = ()
    probable_cause: str | None = None
    confidence: Literal["low", "medium", "high"] = "low"
    missing_evidence: tuple[str, ...] = ()
    recommended_checks: tuple[str, ...] = ()
    corrective_action: str | None = None


class KubeAdapter:
    """Scoped Kubernetes REST adapter with reviewed credentials; no ambient kubeconfig fallback."""

    def __init__(self, credentials: Callable[[str, KubeIdentity], str], *, transport: httpx.BaseTransport | None = None):
        self.credentials = credentials
        self.transport = transport

    def _send(self, method, url, *, connection_id, identity, json_body=None, headers=None, read_body=True):
        token = self.credentials(connection_id, identity)
        if not isinstance(token, str) or not 1 <= len(token) <= 16384:
            raise PermissionError("No reviewed cluster credential is available for this connection.")
        request_headers = {"Authorization": "Bearer " + token}
        if headers:
            request_headers.update(headers)
        with httpx.Client(transport=self.transport, timeout=10.0, trust_env=False, follow_redirects=False) as client:
            with client.stream(method, identity.api_server + url, json=json_body, headers=request_headers) as response:
                body = bytearray()
                if read_body and response.status_code in {200, 201, 202}:
                    for part in response.iter_bytes(chunk_size=8192):
                        body.extend(part)
                        if len(body) > 262144:
                            raise ValueError("Kubernetes response exceeds the reviewed size limit.")
                parsed = json.loads(body) if body else {}
                if not isinstance(parsed, dict):
                    raise ValueError("Kubernetes returned an unsupported response shape.")
                return response.status_code, response.headers, parsed

    def verify_cluster(self, connection_id, identity):
        status, _, body = self._send("GET", f"/api/v1/namespaces/{identity.namespace}", connection_id=connection_id,
                                     identity=identity)
        if status != 200 or body.get("metadata", {}).get("name") != identity.namespace:
            raise PermissionError("Kubernetes did not verify the reviewed namespace.")
        return body

    def inspect(self, connection_id, identity, request):
        kind = resource_kind(request.resource_path)
        parts = resource_parts(request.resource_path)
        base, plural = BASES[kind], RESOURCE_PATHS[kind]
        status, _, body = self._send(
            "GET", f"/{base}/namespaces/{parts['namespace']}/{plural}/{parts['name']}",
            connection_id=connection_id, identity=identity,
        )
        if status != 200 or body.get("metadata", {}).get("name") != parts["name"]:
            raise PermissionError("Kubernetes did not confirm the exact resource.")
        metadata = body.get("metadata", {})
        if kind == "deployment":
            status_obj = body.get("status", {})
            spec = body.get("spec", {})
            annotations = spec.get("template", {}).get("metadata", {}).get("annotations", {})
            return KubeResourceEvidence(
                resource_path=request.resource_path, kind=kind, namespace=parts["namespace"], name=parts["name"],
                uid=metadata.get("uid"), resource_version=metadata.get("resourceVersion"),
                generation=metadata.get("generation"), observed_generation=status_obj.get("observedGeneration"),
                replicas=status_obj.get("replicas"), ready_replicas=status_obj.get("readyReplicas"),
                available_replicas=status_obj.get("availableReplicas"),
                conditions=tuple(c.get("type", "") for c in status_obj.get("conditions", []) if c.get("status") == "True"),
                restart_marker=annotations.get("mercurivops.dev/restartedAt"),
            )
        if kind == "pod":
            status_obj = body.get("status", {})
            container_statuses = tuple(
                f"{c.get('name')}:{c.get('state', {}).get('waiting', {}).get('reason') or 'running'}"
                for c in status_obj.get("containerStatuses", [])
            )
            return KubeResourceEvidence(
                resource_path=request.resource_path, kind=kind, namespace=parts["namespace"], name=parts["name"],
                uid=metadata.get("uid"), resource_version=metadata.get("resourceVersion"), phase=status_obj.get("phase"),
                restart_count=sum(c.get("restartCount", 0) for c in status_obj.get("containerStatuses", [])),
                container_statuses=container_statuses,
            )
        return KubeResourceEvidence(
            resource_path=request.resource_path, kind=kind, namespace=parts["namespace"], name=parts["name"],
            uid=metadata.get("uid"), resource_version=metadata.get("resourceVersion"),
        )

    def inspect_events(self, connection_id, identity, request, *, target_uid=None):
        parts = resource_parts(request.resource_path)
        target = parts["name"]
        status, _, body = self._send(
            "GET", f"/api/v1/namespaces/{parts['namespace']}/events",
            connection_id=connection_id, identity=identity,
        )
        if status != 200:
            raise PermissionError("Kubernetes did not return workload events.")
        if target_uid and not re.fullmatch(r"^[0-9a-f-]{36}$", target_uid):
            raise ValueError("A valid UID is required to scope workload events.")
        events = tuple(
            f"{item.get('type', 'Normal')}: {item.get('reason', '')} {item.get('message', '')[:160]}"
            for item in body.get("items", [])
            if item.get("involvedObject", {}).get("name") == target
            and (target_uid is None or item.get("involvedObject", {}).get("uid") == target_uid)
        )[:16]
        return KubeResourceEvidence(
            resource_path=request.resource_path, kind="events", namespace=parts["namespace"], name=target, events=events,
        )

    def diagnose(self, connection_id, identity, request):
        evidence = self.inspect(connection_id, identity, request)
        if evidence.kind != "deployment":
            raise ValueError("Diagnosis requires an authorized Deployment.")
        events = self.inspect_events(connection_id, identity, request, target_uid=evidence.uid)
        observed = [f"generation {evidence.observed_generation}/{evidence.generation}",
                    f"ready {evidence.ready_replicas}/{evidence.replicas}"] + [f"event: {e}" for e in events.events]
        reasons = " ".join(events.events).lower()
        cause, confidence, checks, action = None, "low", (), None
        if "backoff" in reasons or "crashloop" in reasons:
            cause, confidence = "CrashLoopBackOff (container repeatedly exiting)", "high"
            checks, action = ("Inspect container logs", "Review the readiness/liveness probe"), "Confirm the entrypoint and probe configuration."
        elif "failed to pull image" in reasons or "imagepullbackoff" in reasons or "errimagepull" in reasons:
            cause, confidence = "Image pull failure", "high"
            checks, action = ("Verify the image tag exists", "Check pull secrets"), "Correct the image reference or pull credentials."
        elif "failedscheduling" in reasons:
            cause, confidence = "Failed scheduling", "high"
            checks, action = ("Check resource requests", "Check node availability"), "Adjust resource requests or add capacity."
        elif "progressdeadlineexceeded" in evidence.conditions or "progress deadline" in reasons:
            cause, confidence = "Rollout progress deadline exceeded", "medium"
            checks, action = ("Inspect new Pod status", "Review readiness probes"), "Inspect the new Pods and probe configuration."
        elif evidence.ready_replicas is not None and evidence.replicas is not None and evidence.ready_replicas < evidence.replicas:
            cause, confidence = "Insufficient available replicas", "medium"
            checks, action = ("Inspect Pod status", "Check readiness probes"), "Investigate why replicas are not ready."
        return KubeDiagnosis(
            resource_path=request.resource_path, uid=evidence.uid, observed_evidence=tuple(observed),
            probable_cause=cause, confidence=confidence,
            missing_evidence=() if cause else ("Container logs", "Additional workload events"),
            recommended_checks=checks, corrective_action=action,
        )

    def restart(self, connection_id, identity, request, *, resource_version, uid, marker):
        parts = resource_parts(request.resource_path)
        if parts["kind"] != "deployment":
            raise ValueError("Only a Deployment supports a governed rolling restart.")
        if not re.fullmatch(r"^[0-9a-f-]{36}$", uid) or not re.fullmatch(r"^[0-9]{1,20}$", resource_version):
            raise ValueError("A valid UID and resourceVersion are required.")
        base, plural = BASES["deployment"], RESOURCE_PATHS["deployment"]
        patch = [
            {"op": "test", "path": "/metadata/uid", "value": uid},
            {"op": "test", "path": "/metadata/resourceVersion", "value": resource_version},
            {"op": "add", "path": "/spec/template/metadata/annotations/mercurivops.dev~1restartedAt", "value": marker},
        ]
        status, _, body = self._send(
            "PATCH", f"/{base}/namespaces/{parts['namespace']}/{plural}/{parts['name']}",
            connection_id=connection_id, identity=identity,
            headers={"Content-Type": "application/json-patch+json"}, json_body=patch,
        )
        if status not in {200, 201}:
            raise PermissionError("Kubernetes rejected the conditional restart patch.")
        metadata = body.get("metadata", {})
        return {
            "uid": metadata.get("uid"), "resourceVersion": metadata.get("resourceVersion"),
            "generation": metadata.get("generation"),
        }


def register_kube_reads(registry, extra_operations=()):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Kubernetes workload inspection", technology="kubernetes",
        provider=PROVIDER, category="container_orchestration", mechanism="native_api",
        description="Inspect an exact namespace-scoped Kubernetes Deployment, Pod or Service, or its workload events.",
        environments=("provider",), authentication_methods=("kubernetes_token",),
        minimum_compatibility="Kubernetes REST API v1", maturity="T3", trust="first_party",
    )

    def handler(kind):
        def invoke(arguments, context):
            adapter, connection_id, identity = context
            if kind == "events":
                return adapter.inspect_events(connection_id, identity, arguments)
            if resource_kind(arguments.resource_path) != kind:
                raise PermissionError("The grant does not cover this Kubernetes resource type.")
            return adapter.inspect(connection_id, identity, arguments)
        return invoke

    operations = tuple(RegisteredOperation(
        OperationContract(
            capability_id=capability, connector_id=PROVIDER, name=f"Inspect a Kubernetes {kind}", environment="provider",
            required_permissions=("cluster:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=8192, verification="Kubernetes namespace, resource kind and name", maturity="T3",
        ), KubeResourceRequest, KubeResourceEvidence, handler(kind),
    ) for kind, capability in READ_CAPABILITIES.items())

    def diagnose(arguments, context):
        adapter, connection_id, identity = context
        if resource_kind(arguments.resource_path) != "deployment":
            raise PermissionError("Diagnosis requires an authorized Deployment.")
        return adapter.diagnose(connection_id, identity, arguments)

    diagnose_op = RegisteredOperation(
        OperationContract(
            capability_id=DIAGNOSE, connector_id=PROVIDER, name="Diagnose a Kubernetes Deployment",
            environment="provider", required_permissions=("cluster:read",), risk="R0", max_autonomy="L0",
            mutates_state=False, supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=40,
            max_response_bytes=8192, verification="Kubernetes deployment + workload events", maturity="T3",
        ), KubeResourceRequest, KubeDiagnosis, diagnose,
    )
    registry.register(definition, (*operations, diagnose_op, *extra_operations))
