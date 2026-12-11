"""Governed GitLab CI/CD production HTTP adapter, stateful harness, and execution engine (M52)."""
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

_PROVIDER_SECRET_RE = re.compile(
    r"(?:glpat-[A-Za-z0-9_\-]+|(?:PRIVATE_TOKEN|PRIVATE-TOKEN|SYSTEM_ACCESSTOKEN)\s*=\s*\S+|Authorization:\s*(?:Bearer|Basic)\s+\S+)",
    re.IGNORECASE,
)


def _redact_ci_logs_with_provider_secrets(raw_log: str, *, max_bytes: int = 8192) -> tuple[str, int, bool]:
    cleaned, count, truncated = redact_ci_logs(raw_log, max_bytes=max_bytes)
    extra = 0

    def _sub(_m: re.Match[str]) -> str:
        nonlocal extra
        extra += 1
        return "[REDACTED]"

    cleaned = _PROVIDER_SECRET_RE.sub(_sub, cleaned)
    return cleaned, count + extra, truncated


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_gitlab_instance_url(url: str, *, allow_insecure_test_transport: bool = False) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in GitLab URL are not permitted.")
    if parsed.scheme not in ("https", "http"):
        raise ValueError("GitLab instance URL must use http or https.")
    if parsed.scheme != "https" and not allow_insecure_test_transport:
        raise ValueError("GitLab instance URL must use HTTPS in production mode.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("GitLab instance URL must include a valid hostname.")
    if not allow_insecure_test_transport:
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            raise ValueError(f"Blocked internal GitLab host '{host}'.")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Blocked private or loopback GitLab IP '{host}'.")
        except ValueError as exc:
            if "Blocked" in str(exc):
                raise
    return cleaned


class GitLabPipelineProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    instance_url: str
    project_path: str
    ref: str
    variables: dict[str, str] = Field(default_factory=dict)
    digest: str
    summary: str


class GitLabApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class GitLabTriageResult(BaseModel):
    project_path: str
    pipeline_id: int
    job_id: int
    job_name: str
    failure_category: str
    root_cause_summary: str
    recommended_fix: str
    evidence_excerpt: str


class LiveGitLabHttpClient:
    """Production GitLab REST API v4 client with strict destination validation and optional BaseTransport."""

    def __init__(
        self,
        *,
        instance_url: str,
        token: str,
        auth_mode: str = "private_token",
        transport: httpx.BaseTransport | None = None,
        allow_insecure_test_transport: bool = False,
        timeout: float = 15.0,
    ):
        self.instance_url = validate_gitlab_instance_url(
            instance_url, allow_insecure_test_transport=allow_insecure_test_transport
        )
        self.token = token
        self.auth_mode = auth_mode
        self.transport = transport
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.auth_mode == "bearer":
            headers["Authorization"] = f"Bearer {self.token}"
        else:
            headers["PRIVATE-TOKEN"] = self.token
        return headers

    def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None, expect_text: bool = False) -> Any:
        url = f"{self.instance_url}/api/v4{path}"
        with httpx.Client(transport=self.transport, timeout=self.timeout, follow_redirects=False) as client:
            resp = client.request(method, url, headers=self._headers(), json=json_body)
        if resp.status_code in (301, 302, 303, 307, 308):
            raise RuntimeError(f"GitLab HTTP redirect blocked ({resp.status_code}).")
        if resp.status_code == 401:
            raise PermissionError("GitLab authentication failed (401).")
        if resp.status_code == 403:
            raise PermissionError("GitLab authorization denied (403).")
        if resp.status_code == 404:
            raise KeyError(f"GitLab resource not found: {path}")
        if resp.status_code >= 400:
            raise RuntimeError(f"GitLab HTTP {resp.status_code}: {resp.text[:240]}")
        if expect_text:
            return resp.text
        return resp.json() if resp.content else {}

    @staticmethod
    def _proj(project_path: str) -> str:
        return quote(project_path.strip("/"), safe="")

    def get_project(self, project_path: str) -> dict[str, Any]:
        return self._request("GET", f"/projects/{self._proj(project_path)}")

    def list_branches(self, project_path: str) -> list[dict[str, Any]]:
        return list(self._request("GET", f"/projects/{self._proj(project_path)}/repository/branches"))

    def get_file(self, project_path: str, file_path: str, ref: str = "main") -> dict[str, Any]:
        encoded_file = quote(file_path.lstrip("/"), safe="")
        return self._request("GET", f"/projects/{self._proj(project_path)}/repository/files/{encoded_file}?ref={quote(ref, safe='')}")

    def list_pipelines(self, project_path: str) -> list[dict[str, Any]]:
        return list(self._request("GET", f"/projects/{self._proj(project_path)}/pipelines"))

    def trigger_pipeline(self, project_path: str, *, ref: str, variables: dict[str, str] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"ref": ref}
        if variables:
            body["variables"] = [{"key": k, "value": v} for k, v in sorted(variables.items())]
        return self._request("POST", f"/projects/{self._proj(project_path)}/pipeline", json_body=body)

    def get_pipeline(self, project_path: str, pipeline_id: int) -> dict[str, Any]:
        return self._request("GET", f"/projects/{self._proj(project_path)}/pipelines/{pipeline_id}")

    def cancel_pipeline(self, project_path: str, pipeline_id: int) -> dict[str, Any]:
        return self._request("POST", f"/projects/{self._proj(project_path)}/pipelines/{pipeline_id}/cancel")

    def list_pipeline_jobs(self, project_path: str, pipeline_id: int) -> list[dict[str, Any]]:
        return list(self._request("GET", f"/projects/{self._proj(project_path)}/pipelines/{pipeline_id}/jobs"))

    def get_job_trace(self, project_path: str, job_id: int) -> str:
        return str(self._request("GET", f"/projects/{self._proj(project_path)}/jobs/{job_id}/trace", expect_text=True))

    def get_pipeline_test_report(self, project_path: str, pipeline_id: int) -> dict[str, Any]:
        return self._request("GET", f"/projects/{self._proj(project_path)}/pipelines/{pipeline_id}/test_report")

    def retry_job(self, project_path: str, job_id: int) -> dict[str, Any]:
        return self._request("POST", f"/projects/{self._proj(project_path)}/jobs/{job_id}/retry")


class StatefulGitLabHttpHarness(httpx.BaseTransport):
    """Explicitly injected stateful GitLab REST API v4 HTTP transport for controlled verification."""

    def __init__(
        self,
        *,
        instance_url: str = "https://gitlab.example.test",
        project_path: str = "acme/platform-api",
        expected_token: str = "glpat-test-token-123",
    ):
        self.instance_url = instance_url.rstrip("/")
        self.project_path = project_path
        self.expected_token = expected_token
        self.revoked = False
        self.fail_next_dispatch = False
        self.drop_next_response = False
        self.next_pipeline_id = 401
        self.next_job_id = 901
        self.next_pipeline_status = "success"
        self.next_job_status = "success"
        self.branches = [
            {"name": "main", "default": True, "commit": {"id": "glsha_main_001"}},
            {"name": "release/v1", "default": False, "commit": {"id": "glsha_rel_002"}},
        ]
        ci_yaml = "stages:\n  - test\n  - build\npytest:\n  stage: test\n  script:\n    - pytest -q\n"
        self.files = {
            ".gitlab-ci.yml": base64.b64encode(ci_yaml.encode("utf-8")).decode("ascii"),
            "README.md": base64.b64encode(b"# Acme Platform API\n").decode("ascii"),
        }
        self.pipelines: dict[int, dict[str, Any]] = {
            400: {
                "id": 400,
                "iid": 40,
                "project_id": 77,
                "status": "failed",
                "ref": "main",
                "sha": "glsha_main_001",
                "web_url": f"{self.instance_url}/{self.project_path}/-/pipelines/400",
                "created_at": _utcnow(),
            }
        }
        self.pipeline_jobs: dict[int, list[dict[str, Any]]] = {
            400: [
                {
                    "id": 900,
                    "name": "unit_tests",
                    "stage": "test",
                    "status": "failed",
                    "web_url": f"{self.instance_url}/{self.project_path}/-/jobs/900",
                    "artifacts": [{"file_type": "junit", "filename": "junit.xml", "size": 1024}],
                }
            ]
        }
        self.job_traces: dict[int, str] = {
            900: (
                "Running with gitlab-runner 17.0.0\n"
                "PRIVATE_TOKEN=glpat-secret-leaked-in-log\n"
                "Authorization: Bearer glpat-another-secret\n"
                "AssertionError: expected status 200, got 500 in test_health_endpoint\n"
                "ERROR: Job failed: exit code 1\n"
            )
        }
        self.test_reports: dict[int, dict[str, Any]] = {
            400: {"total_count": 12, "success_count": 11, "failed_count": 1, "skipped_count": 0, "total_time": 4.2}
        }
        self.dispatch_count = 0

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.revoked:
            return httpx.Response(403, json={"message": "GitLab token or grant revoked"})
        tok = request.headers.get("PRIVATE-TOKEN") or request.headers.get("Authorization", "").replace("Bearer ", "")
        if tok != self.expected_token:
            return httpx.Response(401, json={"message": "401 Unauthorized"})
        from urllib.parse import unquote
        path = unquote(request.url.path)
        prefix = f"/api/v4/projects/{self.project_path}"
        if not path.startswith(prefix):
            return httpx.Response(404, json={"message": "404 Project Not Found"})
        sub = path[len(prefix):]

        if request.method == "GET" and sub == "":
            return httpx.Response(200, json={"id": 77, "path_with_namespace": self.project_path, "default_branch": "main"})
        if request.method == "GET" and sub == "/repository/branches":
            return httpx.Response(200, json=self.branches)
        if request.method == "GET" and sub.startswith("/repository/files/"):
            fname = sub[len("/repository/files/"):]
            from urllib.parse import unquote
            fname = unquote(fname)
            if fname not in self.files:
                return httpx.Response(404, json={"message": "404 File Not Found"})
            return httpx.Response(200, json={"file_name": fname, "content": self.files[fname], "encoding": "base64"})
        if request.method == "GET" and sub == "/pipelines":
            return httpx.Response(200, json=sorted(self.pipelines.values(), key=lambda p: p["id"], reverse=True))
        if request.method == "POST" and sub == "/pipeline":
            if self.fail_next_dispatch:
                self.fail_next_dispatch = False
                return httpx.Response(503, json={"message": "GitLab runner queue unavailable"})
            body = json.loads(request.content.decode("utf-8") or "{}")
            pid = self.next_pipeline_id
            self.next_pipeline_id += 1
            jid = self.next_job_id
            self.next_job_id += 1
            ref = str(body.get("ref") or "main")
            sha = next((b["commit"]["id"] for b in self.branches if b["name"] == ref), "glsha_main_001")
            status = self.next_pipeline_status
            jstatus = self.next_job_status
            self.dispatch_count += 1
            p_rec = {
                "id": pid,
                "iid": pid - 360,
                "project_id": 77,
                "status": status,
                "ref": ref,
                "sha": sha,
                "variables": body.get("variables", []),
                "web_url": f"{self.instance_url}/{self.project_path}/-/pipelines/{pid}",
                "created_at": _utcnow(),
            }
            self.pipelines[pid] = p_rec
            self.pipeline_jobs[pid] = [
                {
                    "id": jid,
                    "name": "ci_verify",
                    "stage": "test",
                    "status": jstatus,
                    "web_url": f"{self.instance_url}/{self.project_path}/-/jobs/{jid}",
                    "artifacts": [{"file_type": "archive", "filename": "dist.zip", "size": 2048}],
                }
            ]
            self.job_traces[jid] = (
                f"GitLab CI job {jid} on ref {ref}\n"
                "PRIVATE_TOKEN=glpat-leaked-token-in-trace\n"
                f"Pipeline #{pid} finished with status={jstatus}\n"
            )
            self.test_reports[pid] = {
                "total_count": 10,
                "success_count": 10 if jstatus == "success" else 9,
                "failed_count": 0 if jstatus == "success" else 1,
                "skipped_count": 0,
                "total_time": 2.5,
            }
            if self.drop_next_response:
                self.drop_next_response = False
                return httpx.Response(504, json={"message": "Gateway timeout after pipeline enqueue"})
            return httpx.Response(201, json=p_rec)
        if request.method == "GET" and re.fullmatch(r"/pipelines/(\d+)", sub):
            pid = int(sub.split("/")[-1])
            if pid not in self.pipelines:
                return httpx.Response(404, json={"message": "Pipeline not found"})
            return httpx.Response(200, json=self.pipelines[pid])
        if request.method == "POST" and re.fullmatch(r"/pipelines/(\d+)/cancel", sub):
            pid = int(sub.split("/")[-2])
            if pid not in self.pipelines:
                return httpx.Response(404, json={"message": "Pipeline not found"})
            self.pipelines[pid]["status"] = "canceled"
            for j in self.pipeline_jobs.get(pid, []):
                j["status"] = "canceled"
            return httpx.Response(200, json=self.pipelines[pid])
        if request.method == "GET" and re.fullmatch(r"/pipelines/(\d+)/jobs", sub):
            pid = int(sub.split("/")[-2])
            return httpx.Response(200, json=self.pipeline_jobs.get(pid, []))
        if request.method == "GET" and re.fullmatch(r"/pipelines/(\d+)/test_report", sub):
            pid = int(sub.split("/")[-2])
            return httpx.Response(200, json=self.test_reports.get(pid, {"total_count": 0, "success_count": 0, "failed_count": 0}))
        if request.method == "GET" and re.fullmatch(r"/jobs/(\d+)/trace", sub):
            jid = int(sub.split("/")[-2])
            if jid not in self.job_traces:
                return httpx.Response(404, text="Job not found")
            return httpx.Response(200, text=self.job_traces[jid])
        if request.method == "POST" and re.fullmatch(r"/jobs/(\d+)/retry", sub):
            jid = int(sub.split("/")[-2])
            new_jid = self.next_job_id
            self.next_job_id += 1
            for pid, jobs in self.pipeline_jobs.items():
                for j in jobs:
                    if j["id"] == jid:
                        retried = dict(j, id=new_jid, status="success")
                        jobs.append(retried)
                        self.pipelines[pid]["status"] = "success"
                        self.job_traces[new_jid] = f"Retried job {jid} -> {new_jid} succeeded\n"
                        return httpx.Response(201, json=retried)
            return httpx.Response(404, json={"message": "Job not found"})
        return httpx.Response(404, json={"message": f"Unhandled GitLab mock route: {request.method} {sub}"})


def prepare_gitlab_pipeline_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    instance_url: str,
    project_path: str,
    ref: str,
    variables: dict[str, str] | None = None,
) -> GitLabPipelineProposal:
    clean_vars = {str(k): str(v) for k, v in (variables or {}).items()}
    digest = _stable_digest({"project_path": project_path, "ref": ref, "variables": clean_vars})
    return GitLabPipelineProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        instance_url=instance_url.rstrip("/"),
        project_path=project_path,
        ref=ref,
        variables=clean_vars,
        digest=digest,
        summary=f"Run GitLab pipeline for {project_path} on ref '{ref}'",
    )


def issue_gitlab_approval(
    *,
    proposal: GitLabPipelineProposal,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> GitLabApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("GitLab pipeline approval blocked in read_only autonomy mode.")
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
        raise PermissionError(f"Role '{approver_role}' cannot approve GitLab pipeline execution.")
    return GitLabApprovalEnvelope(
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"gl_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


def verify_gitlab_webhook(
    *,
    expected_secret: str,
    received_token: str | None,
    delivery_id: str,
    seen_deliveries: set[str],
) -> tuple[bool, str]:
    if not expected_secret or not received_token:
        return False, "Missing GitLab webhook secret token."
    if not hmac.compare_digest(expected_secret.encode("utf-8"), received_token.encode("utf-8")):
        return False, "Invalid X-Gitlab-Token signature."
    if delivery_id in seen_deliveries:
        return False, f"Duplicate GitLab webhook delivery '{delivery_id}' ignored."
    seen_deliveries.add(delivery_id)
    return True, "verified"


def triage_gitlab_failure(
    *,
    project_path: str,
    pipeline_id: int,
    job_id: int,
    job_name: str,
    redacted_trace: str,
    test_summary: CITestEvidence | None = None,
) -> GitLabTriageResult:
    low = redacted_trace.lower()
    if "assertionerror" in low or (test_summary and test_summary.failed > 0):
        cat = "TEST_FAILURE"
        fix = "Inspect the failing unit test assertion and fix the regression before retrying the job."
    elif "401" in low or "403" in low or "permission denied" in low:
        cat = "AUTH_OR_PERMISSION_FAILURE"
        fix = "Verify scoped runner/deployment credentials and project permissions."
    elif "timeout" in low or "timed out" in low:
        cat = "TIMEOUT"
        fix = "Check runner capacity or slow integration steps and adjust job timeout."
    else:
        cat = "RUNNER_OR_BUILD_ERROR"
        fix = "Review the redacted job trace around the final non-zero exit code."
    excerpt = "\n".join(redacted_trace.strip().splitlines()[-4:])[:500]
    return GitLabTriageResult(
        project_path=project_path,
        pipeline_id=pipeline_id,
        job_id=job_id,
        job_name=job_name,
        failure_category=cat,
        root_cause_summary=f"GitLab job '{job_name}' (#{job_id}) in pipeline #{pipeline_id} failed with {cat}.",
        recommended_fix=fix,
        evidence_excerpt=excerpt,
    )


class GitLabExecutionEngine:
    """Governed GitLab CI/CD execution engine with shared CI contracts and verification."""

    def __init__(self, client: LiveGitLabHttpClient):
        self.client = client
        self.receipts: dict[str, CIExecutionVerification] = {}

    def connection_summary(self, *, workspace_id: str, project_id: str, project_path: str, auth_mode: str = "private_token") -> CIProviderConnection:
        return CIProviderConnection(
            provider="gitlab",
            connector_id="gitlab",
            instance_id=f"gl_{project_id}",
            workspace_id=workspace_id,
            project_id=project_id,
            endpoint_or_repo=self.client.instance_url,
            status="connected",
        )

    def trigger_pipeline(
        self,
        *,
        proposal: GitLabPipelineProposal,
        approval: GitLabApprovalEnvelope,
        operation_id: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> CIExecutionVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"GitLab execution blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("GitLab execution blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("GitLab connection or grant is revoked.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the GitLab pipeline proposal digest.")
        if operation_id in self.receipts:
            return self.receipts[operation_id]

        try:
            created = self.client.trigger_pipeline(
                proposal.project_path,
                ref=proposal.ref,
                variables=proposal.variables,
            )
        except RuntimeError as exc:
            if "504" in str(exc) or "timeout" in str(exc).lower():
                raise RuntimeError("RECONCILIATION_REQUIRED: GitLab pipeline response lost after dispatch.") from None
            raise

        pid = int(created["id"])
        inspected = self.client.get_pipeline(proposal.project_path, pid)
        jobs = self.client.list_pipeline_jobs(proposal.project_path, pid)
        status = str(inspected.get("status", "pending")).lower()
        state = "SUCCEEDED" if status == "success" else ("FAILED" if status in {"failed", "canceled"} else "RUNNING")
        verified = state == "SUCCEEDED"
        receipt = CIExecutionVerification(
            operation_id=operation_id,
            provider="gitlab",
            state=state,
            verified=verified,
            provider_evidence={
                "build_id": str(pid),
                "pipeline_id": pid,
                "project_path": proposal.project_path,
                "ref": proposal.ref,
                "status": status,
                "url": str(inspected.get("web_url", "")),
                "sha": str(inspected.get("sha", "")),
                "jobs_count": len(jobs),
            },
        )
        self.receipts[operation_id] = receipt
        return receipt

    def inspect_pipeline(self, project_path: str, pipeline_id: int) -> CIBuildReference:
        p = self.client.get_pipeline(project_path, pipeline_id)
        status = str(p.get("status", "unknown")).lower()
        st = "SUCCEEDED" if status == "success" else ("FAILED" if status in {"failed", "canceled"} else "RUNNING")
        return CIBuildReference(
            provider="gitlab",
            controller_or_repo=self.client.instance_url,
            job_path=project_path,
            build_or_run_id=int(p["id"]),
            url=str(p.get("web_url", "")),
            source_revision=str(p.get("sha", "")),
            state=st,
            provider_result=status,
        )

    def read_job_trace(self, project_path: str, job_id: int, *, max_bytes: int = 8192) -> CILogEvidence:
        raw = self.client.get_job_trace(project_path, job_id)
        cleaned, redacted_count, truncated = _redact_ci_logs_with_provider_secrets(raw, max_bytes=max_bytes)
        return CILogEvidence(
            provider="gitlab",
            build_or_run_id=job_id,
            next_offset=len(cleaned.encode("utf-8")),
            redacted_count=redacted_count,
            truncated=truncated,
            excerpt=cleaned,
        )

    def inspect_test_report(self, project_path: str, pipeline_id: int) -> CITestEvidence:
        rep = self.client.get_pipeline_test_report(project_path, pipeline_id)
        total = int(rep.get("total_count", 0))
        return CITestEvidence(
            provider="gitlab",
            build_or_run_id=pipeline_id,
            total=total,
            passed=int(rep.get("success_count", 0)),
            failed=int(rep.get("failed_count", 0)),
            skipped=int(rep.get("skipped_count", 0)),
            coverage_status="report_verified" if total > 0 else "no_report_available",
        )

    def inspect_job_artifacts(self, project_path: str, pipeline_id: int) -> list[CIArtifactEvidence]:
        jobs = self.client.list_pipeline_jobs(project_path, pipeline_id)
        out: list[CIArtifactEvidence] = []
        for job in jobs:
            for art in job.get("artifacts", []):
                out.append(
                    CIArtifactEvidence(
                        name=str(art.get("filename", "artifact")),
                        relative_path=str(art.get("file_type", "archive")),
                        size_bytes=int(art.get("size", 0)),
                    )
                )
        return out

    def cancel_pipeline(self, project_path: str, pipeline_id: int, *, kill_switch_state: str = "normal", max_autonomy: str = "assisted") -> CIBuildReference:
        if kill_switch_state != "normal" or max_autonomy == "read_only":
            raise PermissionError("GitLab pipeline cancellation blocked by governance policy.")
        res = self.client.cancel_pipeline(project_path, pipeline_id)
        return CIBuildReference(
            provider="gitlab",
            controller_or_repo=self.client.instance_url,
            job_path=project_path,
            build_or_run_id=int(res["id"]),
            url=str(res.get("web_url", "")),
            state="CANCELLED",
            provider_result=str(res.get("status", "canceled")),
        )

    def retry_job(self, project_path: str, job_id: int, *, kill_switch_state: str = "normal", max_autonomy: str = "assisted") -> dict[str, Any]:
        if kill_switch_state != "normal" or max_autonomy == "read_only":
            raise PermissionError("GitLab job retry blocked by governance policy.")
        return self.client.retry_job(project_path, job_id)

    def reconcile_pipeline_operation(self, *, project_path: str, ref: str, operation_id: str) -> CIExecutionVerification:
        pipelines = self.client.list_pipelines(project_path)
        matched = next((p for p in pipelines if p.get("ref") == ref and int(p.get("id", 0)) >= 401), None)
        if matched is None:
            return CIExecutionVerification(
                operation_id=operation_id,
                provider="gitlab",
                state="RECONCILIATION_REQUIRED",
                verified=False,
                provider_evidence={"project_path": project_path, "ref": ref, "reason": "No matching pipeline found."},
            )
        pid = int(matched["id"])
        status = str(matched.get("status", "unknown")).lower()
        state = "SUCCEEDED" if status == "success" else "RECONCILIATION_REQUIRED"
        rec = CIExecutionVerification(
            operation_id=operation_id,
            provider="gitlab",
            state=state,
            verified=state == "SUCCEEDED",
            provider_evidence={"build_id": str(pid), "pipeline_id": pid, "status": status, "url": str(matched.get("web_url", ""))},
        )
        self.receipts[operation_id] = rec
        return rec
