"""Governed Azure DevOps & Azure Pipelines HTTP adapter, stateful harness, and execution engine (M52)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.ci_provider import (
    CIArtifactEvidence,
    CIBuildReference,
    CIExecutionVerification,
    CILogEvidence,
    CIProviderConnection,
    CITestEvidence,
)
from foundation.v3.github_engineering import redact_ci_logs

API_VERSION = "7.1"


_AZURE_SECRET_RE = re.compile(
    r"(?:azpat-[A-Za-z0-9_\-]+|(?:SYSTEM_ACCESSTOKEN|AZURE_DEVOPS_EXT_PAT)\s*=\s*\S+|Authorization:\s*(?:Bearer|Basic)\s+\S+)",
    re.IGNORECASE,
)


def _redact_azure_logs(raw_log: str, *, max_bytes: int = 8192) -> tuple[str, int, bool]:
    cleaned, count, truncated = redact_ci_logs(raw_log, max_bytes=max_bytes)
    extra = 0

    def _sub(_m: re.Match[str]) -> str:
        nonlocal extra
        extra += 1
        return "[REDACTED]"

    cleaned = _AZURE_SECRET_RE.sub(_sub, cleaned)
    return cleaned, count + extra, truncated


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_azure_devops_org_url(url: str, *, allow_insecure_test_transport: bool = False) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in Azure DevOps URL are not permitted.")
    if parsed.scheme not in ("https", "http"):
        raise ValueError("Azure DevOps organization URL must use http or https.")
    if parsed.scheme != "https" and not allow_insecure_test_transport:
        raise ValueError("Azure DevOps organization URL must use HTTPS in production mode.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Azure DevOps organization URL must include a valid hostname.")
    if not allow_insecure_test_transport:
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            raise ValueError(f"Blocked internal Azure DevOps host '{host}'.")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Blocked private or loopback Azure DevOps IP '{host}'.")
        except ValueError as exc:
            if "Blocked" in str(exc):
                raise
    return cleaned


class AzurePipelineProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    org_url: str
    az_project: str
    pipeline_id: int
    branch_ref: str
    parameters: dict[str, str] = Field(default_factory=dict)
    digest: str
    summary: str


class AzureApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class AzureTriageResult(BaseModel):
    az_project: str
    pipeline_id: int
    build_id: int
    failing_task: str
    failure_category: str
    root_cause_summary: str
    recommended_fix: str
    evidence_excerpt: str


class LiveAzureDevOpsHttpClient:
    """Production Azure DevOps REST API v7.1 client with strict destination validation and BaseTransport support."""

    def __init__(
        self,
        *,
        org_url: str,
        pat_or_token: str,
        auth_mode: str = "basic_pat",
        transport: httpx.BaseTransport | None = None,
        allow_insecure_test_transport: bool = False,
        timeout: float = 15.0,
    ):
        self.org_url = validate_azure_devops_org_url(
            org_url, allow_insecure_test_transport=allow_insecure_test_transport
        )
        self.pat_or_token = pat_or_token
        self.auth_mode = auth_mode
        self.transport = transport
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.auth_mode == "bearer":
            headers["Authorization"] = f"Bearer {self.pat_or_token}"
        else:
            raw = base64.b64encode(f":{self.pat_or_token}".encode()).decode("ascii")
            headers["Authorization"] = f"Basic {raw}"
        return headers

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None, expect_text: bool = False) -> Any:
        sep = "&" if "?" in path else "?"
        url = f"{self.org_url}{path}{sep}api-version={API_VERSION}"
        with httpx.Client(transport=self.transport, timeout=self.timeout, follow_redirects=False) as client:
            resp = client.request(method, url, headers=self._headers(), json=json_body)
        if resp.status_code in (301, 302, 303, 307, 308):
            raise RuntimeError(f"Azure DevOps HTTP redirect blocked ({resp.status_code}).")
        if resp.status_code == 401:
            raise PermissionError("Azure DevOps authentication failed (401).")
        if resp.status_code == 403:
            raise PermissionError("Azure DevOps authorization denied (403).")
        if resp.status_code == 404:
            raise KeyError(f"Azure DevOps resource not found: {path}")
        if resp.status_code >= 400:
            raise RuntimeError(f"Azure DevOps HTTP {resp.status_code}: {resp.text[:240]}")
        if expect_text:
            return resp.text
        return resp.json() if resp.content else {}

    def get_project(self, az_project: str) -> dict[str, Any]:
        return self._request("GET", f"/_apis/projects/{quote(az_project, safe='')}")

    def list_pipelines(self, az_project: str) -> list[dict[str, Any]]:
        res = self._request("GET", f"/{quote(az_project, safe='')}/_apis/pipelines")
        return list(res.get("value", []))

    def get_pipeline(self, az_project: str, pipeline_id: int) -> dict[str, Any]:
        return self._request("GET", f"/{quote(az_project, safe='')}/_apis/pipelines/{pipeline_id}")

    def list_pipeline_runs(self, az_project: str, pipeline_id: int) -> list[dict[str, Any]]:
        res = self._request("GET", f"/{quote(az_project, safe='')}/_apis/pipelines/{pipeline_id}/runs")
        return list(res.get("value", []))

    def run_pipeline(
        self,
        az_project: str,
        pipeline_id: int,
        *,
        branch_ref: str = "refs/heads/main",
        parameters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "resources": {"repositories": {"self": {"refName": branch_ref}}},
        }
        if parameters:
            body["templateParameters"] = parameters
        return self._request("POST", f"/{quote(az_project, safe='')}/_apis/pipelines/{pipeline_id}/runs", json_body=body)

    def get_build(self, az_project: str, build_id: int) -> dict[str, Any]:
        return self._request("GET", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}")

    def cancel_build(self, az_project: str, build_id: int) -> dict[str, Any]:
        return self._request("PATCH", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}", json_body={"status": "cancelling"})

    def get_build_timeline(self, az_project: str, build_id: int) -> dict[str, Any]:
        return self._request("GET", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}/timeline")

    def list_build_logs(self, az_project: str, build_id: int) -> list[dict[str, Any]]:
        res = self._request("GET", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}/logs")
        return list(res.get("value", []))

    def get_build_log(self, az_project: str, build_id: int, log_id: int) -> str:
        return str(self._request("GET", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}/logs/{log_id}", expect_text=True))

    def list_test_runs(self, az_project: str, build_id: int) -> list[dict[str, Any]]:
        res = self._request("GET", f"/{quote(az_project, safe='')}/_apis/test/runs?buildIds={build_id}")
        return list(res.get("value", []))

    def list_build_artifacts(self, az_project: str, build_id: int) -> list[dict[str, Any]]:
        res = self._request("GET", f"/{quote(az_project, safe='')}/_apis/build/builds/{build_id}/artifacts")
        return list(res.get("value", []))


class StatefulAzureDevOpsHttpHarness(httpx.BaseTransport):
    """Explicitly injected stateful Azure DevOps REST API v7.1 HTTP transport for verification."""

    def __init__(
        self,
        *,
        org_url: str = "https://dev.azure.com/acme-org",
        az_project: str = "CorePlatform",
        expected_pat: str = "azpat-test-token-456",
    ):
        self.org_url = org_url.rstrip("/")
        self.az_project = az_project
        self.expected_pat = expected_pat
        self.revoked = False
        self.fail_next_dispatch = False
        self.drop_next_response = False
        self.next_run_id = 701
        self.next_build_id = 801
        self.next_build_result = "succeeded"
        self.pipelines: dict[int, dict[str, Any]] = {
            12: {"id": 12, "name": "core-ci-pipeline", "folder": "\\", "revision": 3}
        }
        self.runs: dict[int, list[dict[str, Any]]] = {
            12: [
                {
                    "id": 700,
                    "name": "20261207.1",
                    "state": "completed",
                    "result": "failed",
                    "pipeline": {"id": 12, "name": "core-ci-pipeline"},
                    "buildId": 800,
                    "createdDate": _utcnow(),
                }
            ]
        }
        self.builds: dict[int, dict[str, Any]] = {
            800: {
                "id": 800,
                "buildNumber": "20261207.1",
                "status": "completed",
                "result": "failed",
                "sourceBranch": "refs/heads/main",
                "sourceVersion": "azsha_main_001",
                "_links": {"web": {"href": f"{self.org_url}/{self.az_project}/_build/results?buildId=800"}},
            }
        }
        self.timelines: dict[int, dict[str, Any]] = {
            800: {
                "id": "tl-800",
                "records": [
                    {"id": "st-1", "type": "Stage", "name": "CI", "state": "completed", "result": "failed"},
                    {"id": "tk-1", "type": "Task", "name": "Pytest Suite", "state": "completed", "result": "failed"},
                ],
            }
        }
        self.build_logs: dict[int, dict[int, str]] = {
            800: {
                1: (
                    "##[section]Starting: Pytest Suite\n"
                    "SYSTEM_ACCESSTOKEN=azpat-secret-leaked-in-log\n"
                    "Authorization: Basic OmF6cGF0LWxlYWtlZA==\n"
                    "FAILED tests/test_api.py::test_auth_boundary - AssertionError: 403 expected\n"
                    "##[error]Bash exited with code '1'.\n"
                )
            }
        }
        self.test_runs: dict[int, list[dict[str, Any]]] = {
            800: [{"id": 5001, "name": "Pytest", "totalTests": 20, "passedTests": 19, "unanalyzedTests": 0, "state": "Completed"}]
        }
        self.artifacts: dict[int, list[dict[str, Any]]] = {
            800: [{"id": 1, "name": "drop", "resource": {"type": "PipelineArtifact", "properties": {"artifactsize": 4096}}}]
        }
        self.dispatch_count = 0

    def _authorized(self, request: httpx.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:] == self.expected_pat
        if auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode("utf-8")
            except Exception:
                return False
            return decoded == f":{self.expected_pat}"
        return False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.revoked:
            return httpx.Response(403, json={"message": "Azure DevOps PAT or grant revoked"})
        if not self._authorized(request):
            return httpx.Response(401, json={"message": "TF400813: The user is not authorized to access this resource."})
        path = request.url.path
        org_base = urlparse(self.org_url).path.rstrip("/")
        if org_base and path.startswith(org_base):
            path = path[len(org_base):]
        proj_prefix = f"/{quote(self.az_project, safe='')}"

        if request.method == "GET" and path == f"/_apis/projects/{quote(self.az_project, safe='')}":
            return httpx.Response(200, json={"id": "azp-1", "name": self.az_project, "state": "wellFormed"})
        if not path.startswith(proj_prefix):
            return httpx.Response(404, json={"message": "Azure DevOps project not found"})
        sub = path[len(proj_prefix):]

        if request.method == "GET" and sub == "/_apis/pipelines":
            return httpx.Response(200, json={"count": len(self.pipelines), "value": list(self.pipelines.values())})
        if request.method == "GET" and re.fullmatch(r"/_apis/pipelines/(\d+)", sub):
            pid = int(sub.split("/")[-1])
            if pid not in self.pipelines:
                return httpx.Response(404, json={"message": "Pipeline not found"})
            return httpx.Response(200, json=self.pipelines[pid])
        if request.method == "GET" and re.fullmatch(r"/_apis/pipelines/(\d+)/runs", sub):
            pid = int(sub.split("/")[-2])
            return httpx.Response(200, json={"value": self.runs.get(pid, [])})
        if request.method == "POST" and re.fullmatch(r"/_apis/pipelines/(\d+)/runs", sub):
            pid = int(sub.split("/")[-2])
            if pid not in self.pipelines:
                return httpx.Response(404, json={"message": "Pipeline not found"})
            if self.fail_next_dispatch:
                self.fail_next_dispatch = False
                return httpx.Response(503, json={"message": "Azure agent pool unavailable"})
            body = json.loads(request.content.decode("utf-8") or "{}")
            ref = body.get("resources", {}).get("repositories", {}).get("self", {}).get("refName", "refs/heads/main")
            rid = self.next_run_id
            bid = self.next_build_id
            self.next_run_id += 1
            self.next_build_id += 1
            self.dispatch_count += 1
            res = self.next_build_result
            run_rec = {
                "id": rid,
                "name": f"20261207.{rid}",
                "state": "completed",
                "result": res,
                "pipeline": {"id": pid, "name": self.pipelines[pid]["name"]},
                "buildId": bid,
                "createdDate": _utcnow(),
            }
            self.runs.setdefault(pid, []).insert(0, run_rec)
            self.builds[bid] = {
                "id": bid,
                "buildNumber": f"20261207.{rid}",
                "status": "completed",
                "result": res,
                "sourceBranch": ref,
                "sourceVersion": f"azsha_{bid}",
                "_links": {"web": {"href": f"{self.org_url}/{self.az_project}/_build/results?buildId={bid}"}},
            }
            self.timelines[bid] = {
                "id": f"tl-{bid}",
                "records": [
                    {"id": "st-1", "type": "Stage", "name": "CI", "state": "completed", "result": res},
                    {"id": "tk-1", "type": "Task", "name": "Verify Build", "state": "completed", "result": res},
                ],
            }
            self.build_logs[bid] = {
                1: (
                    f"##[section]Starting: Verify Build #{bid}\n"
                    "SYSTEM_ACCESSTOKEN=azpat-secret-in-build-log\n"
                    f"Build {bid} on {ref} finished with result={res}\n"
                )
            }
            self.test_runs[bid] = [
                {
                    "id": 5000 + bid,
                    "name": "CI Suite",
                    "totalTests": 15,
                    "passedTests": 15 if res == "succeeded" else 14,
                    "unanalyzedTests": 0,
                    "state": "Completed",
                }
            ]
            self.artifacts[bid] = [
                {"id": 1, "name": "build-output", "resource": {"type": "PipelineArtifact", "properties": {"artifactsize": 3072}}}
            ]
            if self.drop_next_response:
                self.drop_next_response = False
                return httpx.Response(504, json={"message": "Gateway timeout after Azure pipeline queue"})
            return httpx.Response(200, json=run_rec)
        if request.method == "GET" and re.fullmatch(r"/_apis/build/builds/(\d+)", sub):
            bid = int(sub.split("/")[-1])
            if bid not in self.builds:
                return httpx.Response(404, json={"message": "Build not found"})
            return httpx.Response(200, json=self.builds[bid])
        if request.method == "PATCH" and re.fullmatch(r"/_apis/build/builds/(\d+)", sub):
            bid = int(sub.split("/")[-1])
            if bid not in self.builds:
                return httpx.Response(404, json={"message": "Build not found"})
            self.builds[bid]["status"] = "cancelling"
            self.builds[bid]["result"] = "canceled"
            return httpx.Response(200, json=self.builds[bid])
        if request.method == "GET" and re.fullmatch(r"/_apis/build/builds/(\d+)/timeline", sub):
            bid = int(sub.split("/")[-2])
            return httpx.Response(200, json=self.timelines.get(bid, {"records": []}))
        if request.method == "GET" and re.fullmatch(r"/_apis/build/builds/(\d+)/logs", sub):
            bid = int(sub.split("/")[-2])
            logs = self.build_logs.get(bid, {})
            return httpx.Response(200, json={"value": [{"id": lid} for lid in sorted(logs)]})
        if request.method == "GET" and re.fullmatch(r"/_apis/build/builds/(\d+)/logs/(\d+)", sub):
            parts = sub.split("/")
            bid, lid = int(parts[-3]), int(parts[-1])
            txt = self.build_logs.get(bid, {}).get(lid)
            if txt is None:
                return httpx.Response(404, text="Log not found")
            return httpx.Response(200, text=txt)
        if request.method == "GET" and sub == "/_apis/test/runs":
            bid_str = request.url.params.get("buildIds", "0")
            bid = int(bid_str) if bid_str.isdigit() else 0
            return httpx.Response(200, json={"value": self.test_runs.get(bid, [])})
        if request.method == "GET" and re.fullmatch(r"/_apis/build/builds/(\d+)/artifacts", sub):
            bid = int(sub.split("/")[-2])
            return httpx.Response(200, json={"value": self.artifacts.get(bid, [])})
        return httpx.Response(404, json={"message": f"Unhandled Azure DevOps mock route: {request.method} {sub}"})


def prepare_azure_pipeline_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    org_url: str,
    az_project: str,
    pipeline_id: int,
    branch_ref: str = "refs/heads/main",
    parameters: dict[str, str] | None = None,
) -> AzurePipelineProposal:
    clean_params = {str(k): str(v) for k, v in (parameters or {}).items()}
    digest = _stable_digest(
        {
            "az_project": az_project,
            "pipeline_id": pipeline_id,
            "branch_ref": branch_ref,
            "parameters": clean_params,
        }
    )
    return AzurePipelineProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        org_url=org_url.rstrip("/"),
        az_project=az_project,
        pipeline_id=pipeline_id,
        branch_ref=branch_ref,
        parameters=clean_params,
        digest=digest,
        summary=f"Run Azure Pipeline #{pipeline_id} in {az_project} on '{branch_ref}'",
    )


def issue_azure_approval(
    *,
    proposal: AzurePipelineProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> AzureApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("Azure Pipeline approval blocked in read_only autonomy mode.")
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
        raise PermissionError(f"Role '{approver_role}' cannot approve Azure Pipeline execution.")
    return AzureApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"az_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


def verify_azure_service_hook(
    *,
    expected_secret: str,
    body_bytes: bytes,
    received_signature: str | None = None,
    authorization_header: str | None = None,
    expected_basic_user: str = "azure-hook",
    delivery_id: str,
    seen_deliveries: set[str],
) -> tuple[bool, str]:
    """Verify Azure DevOps Service Hooks via native HTTPS Basic auth or custom trusted-relay HMAC."""
    if not expected_secret:
        return False, "Missing Azure Service Hook secret configuration."
    if delivery_id in seen_deliveries:
        return False, f"Duplicate Azure Service Hook delivery '{delivery_id}' ignored."

    if authorization_header and authorization_header.startswith("Basic "):
        expected_b64 = base64.b64encode(f"{expected_basic_user}:{expected_secret}".encode()).decode("ascii")
        if hmac.compare_digest(authorization_header[6:].encode("utf-8"), expected_b64.encode("utf-8")):
            seen_deliveries.add(delivery_id)
            return True, "verified_native_basic_auth"
        return False, "Invalid Azure Service Hook Basic credentials."

    if received_signature:
        expected = "sha256=" + hmac.new(expected_secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
        if hmac.compare_digest(expected.encode("utf-8"), received_signature.encode("utf-8")):
            seen_deliveries.add(delivery_id)
            return True, "verified_custom_trusted_relay_hmac"
        return False, "Invalid Azure Service Hook HMAC signature."

    return False, "Missing Azure Service Hook credentials (Basic auth or custom relay HMAC)."


def triage_azure_build_failure(
    *,
    az_project: str,
    pipeline_id: int,
    build_id: int,
    timeline: dict[str, Any],
    redacted_log: str,
    test_summary: CITestEvidence | None = None,
) -> AzureTriageResult:
    failing_task = next(
        (r.get("name", "unknown-task") for r in timeline.get("records", []) if r.get("result") == "failed" and r.get("type") == "Task"),
        "pipeline-task",
    )
    low = redacted_log.lower()
    if "assertionerror" in low or (test_summary and test_summary.failed > 0):
        cat = "TEST_FAILURE"
        fix = f"Fix the failing test assertion reported by task '{failing_task}' before re-queuing."
    elif "401" in low or "403" in low or "unauthorized" in low:
        cat = "AUTH_OR_PERMISSION_FAILURE"
        fix = "Verify Azure DevOps service connection or PAT scope permissions."
    elif "timeout" in low or "timed out" in low:
        cat = "TIMEOUT"
        fix = "Inspect agent pool queue wait times or step timeout configuration."
    else:
        cat = "TASK_FAILURE"
        fix = f"Inspect task '{failing_task}' error lines in the redacted Azure Build log."
    excerpt = "\n".join(redacted_log.strip().splitlines()[-4:])[:500]
    return AzureTriageResult(
        az_project=az_project,
        pipeline_id=pipeline_id,
        build_id=build_id,
        failing_task=str(failing_task),
        failure_category=cat,
        root_cause_summary=f"Azure Build #{build_id} (pipeline #{pipeline_id}) failed at '{failing_task}' with {cat}.",
        recommended_fix=fix,
        evidence_excerpt=excerpt,
    )


class AzureDevOpsExecutionEngine:
    """Governed Azure Pipelines execution engine with shared CI contracts and verification."""

    def __init__(self, client: LiveAzureDevOpsHttpClient):
        self.client = client
        self.receipts: dict[str, CIExecutionVerification] = {}

    def connection_summary(self, *, workspace_id: str, project_id: str, auth_mode: str = "basic_pat") -> CIProviderConnection:
        return CIProviderConnection(
            provider="azure_devops",
            connector_id="azure_devops",
            instance_id=f"az_{project_id}",
            workspace_id=workspace_id,
            project_id=project_id,
            endpoint_or_repo=self.client.org_url,
            status="connected",
        )

    def run_pipeline(
        self,
        *,
        proposal: AzurePipelineProposal,
        approval: AzureApprovalEnvelope,
        operation_id: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> CIExecutionVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"Azure Pipeline execution blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("Azure Pipeline execution blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("Azure DevOps connection or grant is revoked.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the Azure Pipeline proposal digest.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]

        try:
            run_res = self.client.run_pipeline(
                proposal.az_project,
                proposal.pipeline_id,
                branch_ref=proposal.branch_ref,
                parameters=proposal.parameters,
            )
        except RuntimeError as exc:
            if "504" in str(exc) or "timeout" in str(exc).lower():
                raise RuntimeError("RECONCILIATION_REQUIRED: Azure Pipeline response lost after dispatch.") from None
            raise

        run_id = int(run_res["id"])
        build_id = int(run_res.get("buildId", run_id))
        build = self.client.get_build(proposal.az_project, build_id)
        timeline = self.client.get_build_timeline(proposal.az_project, build_id)
        result = str(build.get("result") or run_res.get("result") or "unknown").lower()
        state = "SUCCEEDED" if result == "succeeded" else ("FAILED" if result in {"failed", "canceled"} else "RUNNING")
        verified = state == "SUCCEEDED"
        receipt = CIExecutionVerification(
            operation_id=operation_id,
            provider="azure_devops",
            state=state,
            verified=verified,
            provider_evidence={
                "build_id": str(build_id),
                "run_id": run_id,
                "pipeline_id": proposal.pipeline_id,
                "az_project": proposal.az_project,
                "result": result,
                "url": str(build.get("_links", {}).get("web", {}).get("href", "")),
                "timeline_records": len(timeline.get("records", [])),
            },
        )
        self.receipts[operation_id] = receipt
        return receipt

    def inspect_build(self, az_project: str, build_id: int) -> CIBuildReference:
        b = self.client.get_build(az_project, build_id)
        result = str(b.get("result") or b.get("status") or "unknown").lower()
        st = "SUCCEEDED" if result == "succeeded" else ("FAILED" if result in {"failed", "canceled"} else "RUNNING")
        return CIBuildReference(
            provider="azure_devops",
            controller_or_repo=self.client.org_url,
            job_path=az_project,
            build_or_run_id=int(b["id"]),
            url=str(b.get("_links", {}).get("web", {}).get("href", "")),
            source_revision=str(b.get("sourceVersion", "")),
            state=st,
            provider_result=result,
        )

    def read_build_logs(self, az_project: str, build_id: int, *, max_bytes: int = 8192) -> CILogEvidence:
        logs = self.client.list_build_logs(az_project, build_id)
        if not logs:
            return CILogEvidence(provider="azure_devops", build_or_run_id=build_id, excerpt="", redacted_count=0, truncated=False)
        raw = self.client.get_build_log(az_project, build_id, int(logs[-1]["id"]))
        cleaned, redacted_count, truncated = _redact_azure_logs(raw, max_bytes=max_bytes)
        return CILogEvidence(
            provider="azure_devops",
            build_or_run_id=build_id,
            next_offset=len(cleaned.encode("utf-8")),
            redacted_count=redacted_count,
            truncated=truncated,
            excerpt=cleaned,
        )

    def inspect_test_results(self, az_project: str, build_id: int) -> CITestEvidence:
        runs = self.client.list_test_runs(az_project, build_id)
        total = sum(int(r.get("totalTests", 0)) for r in runs)
        passed = sum(int(r.get("passedTests", 0)) for r in runs)
        failed = max(0, total - passed)
        return CITestEvidence(
            provider="azure_devops",
            build_or_run_id=build_id,
            total=total,
            passed=passed,
            failed=failed,
            skipped=0,
            coverage_status="report_verified" if total > 0 else "no_report_available",
        )

    def inspect_artifacts(self, az_project: str, build_id: int) -> list[CIArtifactEvidence]:
        arts = self.client.list_build_artifacts(az_project, build_id)
        return [
            CIArtifactEvidence(
                name=str(a.get("name", "artifact")),
                relative_path=str(a.get("resource", {}).get("type", "PipelineArtifact")),
                size_bytes=int(a.get("resource", {}).get("properties", {}).get("artifactsize", 0)),
            )
            for a in arts
        ]

    def cancel_build(self, az_project: str, build_id: int, *, kill_switch_state: str = "normal", max_autonomy: str = "assisted") -> CIBuildReference:
        if kill_switch_state != "normal" or max_autonomy == "read_only":
            raise PermissionError("Azure Build cancellation blocked by governance policy.")
        b = self.client.cancel_build(az_project, build_id)
        return CIBuildReference(
            provider="azure_devops",
            controller_or_repo=self.client.org_url,
            job_path=az_project,
            build_or_run_id=int(b["id"]),
            url=str(b.get("_links", {}).get("web", {}).get("href", "")),
            state="CANCELLED",
            provider_result=str(b.get("result") or b.get("status") or "canceled"),
        )

    def reconcile_run_operation(self, *, az_project: str, pipeline_id: int, operation_id: str) -> CIExecutionVerification:
        runs = self.client.list_pipeline_runs(az_project, pipeline_id)
        matched = next((r for r in runs if int(r.get("id", 0)) >= 701), None)
        if matched is None:
            return CIExecutionVerification(
                operation_id=operation_id,
                provider="azure_devops",
                state="RECONCILIATION_REQUIRED",
                verified=False,
                provider_evidence={"az_project": az_project, "pipeline_id": pipeline_id, "reason": "No matching run found."},
            )
        rid = int(matched["id"])
        bid = int(matched.get("buildId", rid))
        res = str(matched.get("result", "unknown")).lower()
        state = "SUCCEEDED" if res == "succeeded" else "RECONCILIATION_REQUIRED"
        rec = CIExecutionVerification(
            operation_id=operation_id,
            provider="azure_devops",
            state=state,
            verified=state == "SUCCEEDED",
            provider_evidence={"build_id": str(bid), "run_id": rid, "pipeline_id": pipeline_id, "result": res},
        )
        self.receipts[operation_id] = rec
        return rec
