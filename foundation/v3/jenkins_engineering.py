"""M51 Governed Jenkins Engineering Engine, Production HTTP Adapter, Stateful HTTP Transport Harness & Verification."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import quote, unquote, urlparse

import httpx
from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.github_connector import ProviderOperationState
from foundation.v3.github_engineering import redact_ci_logs
from foundation.v3.jenkins_connector import (
    BuildArtifactsResult,
    BuildInspectResult,
    BuildLogsResult,
    BuildScheduleResult,
    BuildsListResult,
    BuildTestsResult,
    CancelBuildOrQueueResult,
    ControllerInspectResult,
    JobInspectResult,
    JobsListResult,
    PipelineValidateResult,
    QueueInspectResult,
)

JENKINS_STATE_MAP: dict[str | None, str] = {
    "SUCCESS": "SUCCEEDED",
    "FAILURE": "FAILED",
    "UNSTABLE": "UNSTABLE",
    "ABORTED": "CANCELLED",
    "NOT_BUILT": "FAILED",
    None: "RUNNING",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _canonical_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def validate_jenkins_controller_url(
    url: str,
    *,
    allow_insecure_test_transport: bool = False,
) -> str:
    """Validate Jenkins controller URL against SSRF, embedded-credential, and TLS policy."""
    raw = url.strip().rstrip("/")
    parsed = urlparse(raw)
    if parsed.username or parsed.password:
        raise ValueError("Embedded credentials in controller URL are forbidden.")
    if parsed.query or parsed.fragment:
        raise ValueError("Controller base URL must not contain query or fragment.")
    if parsed.scheme != "https" and not (allow_insecure_test_transport and parsed.scheme == "http"):
        raise ValueError("Jenkins controller URL must use HTTPS.")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("Invalid Jenkins controller host.")
    if host in {"metadata.google.internal", "169.254.169.254"}:
        raise ValueError("Cloud metadata endpoints are forbidden.")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_multicast:
            raise ValueError("Link-local and multicast addresses are forbidden.")
        if (ip.is_private or ip.is_loopback) and not allow_insecure_test_transport:
            raise ValueError("Private/loopback Jenkins destinations require an enrolled trusted transport boundary.")
    except ValueError as exc:
        if "forbidden" in str(exc) or "trusted" in str(exc):
            raise
        if host in {"localhost", "localhost.localdomain"} and not allow_insecure_test_transport:
            raise ValueError("Loopback Jenkins destinations require an enrolled trusted transport boundary.") from None
    decoded_path = unquote(parsed.path or "")
    if ".." in decoded_path.split("/"):
        raise ValueError("Path traversal in controller context path is forbidden.")
    return raw


def encode_jenkins_job_path(job_path: str) -> str:
    """Safely encode a Jenkins job or nested folder path into /job/<seg>/job/<seg>."""
    cleaned = job_path.strip().strip("/")
    if not cleaned:
        raise ValueError("Jenkins job path cannot be empty.")
    segments = [s for s in cleaned.split("/") if s]
    if any(s in {".", ".."} or "\\" in s or "?" in s or "#" in s for s in segments):
        raise ValueError(f"Unsafe Jenkins job path rejected: {job_path}")
    return "".join(f"/job/{quote(seg, safe='')}" for seg in segments)


def validate_safe_jenkins_xml(xml_text: str, max_bytes: int = 256_000) -> ET.Element:
    """Parse Jenkins job XML safely, rejecting DOCTYPE, ENTITY, and oversized payloads."""
    if len(xml_text.encode("utf-8")) > max_bytes:
        raise ValueError("Jenkins XML configuration exceeds maximum allowed size.")
    low = xml_text.lower()
    if "<!doctype" in low or "<!entity" in low:
        raise ValueError("Unsafe XML DTD/ENTITY declaration rejected.")
    return ET.fromstring(xml_text)


def classify_jenkinsfile_effects(jenkinsfile: str) -> dict[str, Any]:
    """Classify Declarative/Scripted Jenkinsfile effects and security risks."""
    low = jenkinsfile.lower()
    effects: list[str] = []
    if any(k in low for k in ("pytest", "npm test", "junit", "mvn test", "go test")):
        effects.append("test")
    if any(k in low for k in ("npm run build", "docker build", "mvn package")):
        effects.append("build")
    if any(k in low for k in ("terraform apply", "kubectl apply", "helm upgrade", "deploy")):
        effects.append("deployment_or_infra_mutation")
    if any(k in low for k in ("docker push", "npm publish", "twine upload")):
        effects.append("package_or_container_publication")
    dangerous: list[str] = []
    if "evaluate(" in low or "groovy.util.eval" in low:
        dangerous.append("dynamic_groovy_eval")
    if "${params." in jenkinsfile and ("sh " in low or "bat " in low):
        dangerous.append("parameter_shell_interpolation")
    consequential = bool({"deployment_or_infra_mutation", "package_or_container_publication"} & set(effects)) or bool(dangerous)
    return {
        "effects": effects or ["unknown"],
        "dangerous_patterns": dangerous,
        "test_only": not consequential and "test" in effects,
        "consequential": consequential,
        "runs_on_controller_any": "agent any" in low,
    }


def validate_jenkinsfile_static(jenkinsfile: str) -> PipelineValidateResult:
    text = jenkinsfile.strip()
    errors: list[str] = []
    if "pipeline" not in text and "node" not in text:
        errors.append("Missing top-level 'pipeline {' or 'node {' block.")
    if text.count("{") != text.count("}"):
        errors.append("Unbalanced braces in Jenkinsfile.")
    effects = classify_jenkinsfile_effects(text)
    return PipelineValidateResult(valid=len(errors) == 0, controller_validated=False, errors=errors, effects=effects)


def validate_build_parameters(
    supplied: dict[str, Any],
    schema: list[dict[str, Any]],
) -> dict[str, Any]:
    """Validate build parameters strictly against job parameter definitions."""
    by_name = {p["name"]: p for p in schema}
    validated: dict[str, Any] = {}
    for k, v in supplied.items():
        if k not in by_name:
            raise ValueError(f"Unknown Jenkins build parameter '{k}' rejected.")
        spec = by_name[k]
        ptype = spec.get("type", "string")
        if ptype in {"password", "file", "credentials"}:
            raise ValueError(f"Sensitive/unsupported parameter type '{ptype}' for '{k}' rejected.")
        if ptype == "boolean":
            if not isinstance(v, bool):
                raise ValueError(f"Parameter '{k}' must be boolean.")
            validated[k] = v
        elif ptype == "choice":
            choices = spec.get("choices", [])
            if str(v) not in choices:
                raise ValueError(f"Parameter '{k}' value '{v}' not in allowed choices {choices}.")
            validated[k] = str(v)
        elif ptype == "integer":
            if isinstance(v, bool) or not isinstance(v, int):
                raise ValueError(f"Parameter '{k}' must be integer.")
            validated[k] = v
        else:
            sval = str(v)
            if len(sval) > 256 or any(ch in sval for ch in ("\n", "\r", ";", "`", "$(")):
                raise ValueError(f"Unsafe or oversized string parameter value for '{k}'.")
            validated[k] = sval
    for p in schema:
        if p.get("required") and p["name"] not in validated:
            if "default" in p and p["default"] is not None:
                validated[p["name"]] = p["default"]
            else:
                raise ValueError(f"Missing required Jenkins build parameter '{p['name']}'.")
    return validated


class JenkinsBuildProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    connector_instance_id: str
    connection_revision: int = 1
    controller_url: str
    job_path: str
    config_fingerprint: str
    source_revision: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    expected_effects: dict[str, Any] = Field(default_factory=dict)
    required_permissions: list[str] = Field(default_factory=lambda: ["Job/Build", "Job/Read"])
    proposal_digest: str
    expires_at: int
    created_at: str = Field(default_factory=_now_iso)


class JenkinsApprovalEnvelope(BaseModel):
    approval_id: str
    workspace_id: str
    project_id: str
    controller_url: str
    job_path: str
    config_fingerprint: str
    actor_id: str
    actor_role: str
    proposal_id: str
    proposal_digest: str
    approved_operations: list[str] = Field(default_factory=list)
    expires_at: int
    approval_digest: str
    approved_at: str = Field(default_factory=_now_iso)


class JenkinsOperationReceipt(BaseModel):
    operation_id: str
    workspace_id: str
    project_id: str
    controller_url: str
    job_path: str
    operation_type: str
    params_digest: str
    config_fingerprint: str
    approval_digest: str | None = None
    state: ProviderOperationState
    queue_id: int | None = None
    build_number: int | None = None
    external_refs: dict[str, Any] = Field(default_factory=dict)
    verification: dict[str, Any] = Field(default_factory=dict)
    reconciliation: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    updated_at: str = Field(default_factory=_now_iso)


class JenkinsFailureTriageResult(BaseModel):
    job_path: str
    build_number: int
    failure_category: str
    observed_error: str
    inferred_explanation: str
    confirmed_root_cause: str | None = None
    failed_test_names: list[str] = Field(default_factory=list)
    unresolved_information: list[str] = Field(default_factory=list)
    proposed_repair_files: dict[str, str] = Field(default_factory=dict)


class M52CIProviderHandoff(BaseModel):
    handoff_version: str = "m52.handoff.v1"
    workspace_id: str
    project_id: str
    connector_sdk_version: str = "1.0.0"
    github_maturity: str = "T4_LOCAL_VERIFIED"
    jenkins_maturity: str = "T4_LOCAL_VERIFIED"
    shared_operation_families: list[str] = Field(
        default_factory=lambda: [
            "discover_pipelines",
            "inspect_configuration",
            "prepare_execution_proposal",
            "approve_exact_digest",
            "trigger_execution",
            "correlate_queue_or_run",
            "inspect_bounded_logs",
            "inspect_test_results",
            "cancel_execution",
            "triage_failure",
            "reconcile_lost_response",
        ]
    )
    target_m52_providers: list[str] = Field(default_factory=lambda: ["gitlab_ci", "azure_pipelines"])
    external_blockers: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=_now_iso)


class LiveJenkinsHttpClient:
    """Production Jenkins Remote Access API HTTP client using username + API token Basic auth."""

    def __init__(
        self,
        *,
        controller_url: str,
        username: str,
        api_token: str,
        transport: httpx.BaseTransport | None = None,
        allow_insecure_test_transport: bool = False,
        verify_tls: bool = True,
        timeout: float = 15.0,
        max_response_bytes: int = 262_144,
    ):
        if not username.strip() or not api_token.strip():
            raise PermissionError("Jenkins username and API token are required.")
        self.controller_url = validate_jenkins_controller_url(
            controller_url, allow_insecure_test_transport=allow_insecure_test_transport
        )
        self.transport = transport
        self.verify_tls = verify_tls
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes
        raw_auth = f"{username}:{api_token}".encode()
        self._auth_header = "Basic " + base64.b64encode(raw_auth).decode("ascii")

    def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None, content: str | None = None) -> httpx.Response:
        headers = {"Authorization": self._auth_header, "Accept": "application/json"}
        with httpx.Client(transport=self.transport, verify=self.verify_tls, follow_redirects=False, timeout=self.timeout) as client:
            resp = client.request(method, f"{self.controller_url}{path}", headers=headers, params=params, content=content)
        if len(resp.content) > self.max_response_bytes:
            raise ValueError("Jenkins response exceeded maximum bounded size.")
        if resp.status_code == 401:
            raise PermissionError("Jenkins authentication failed (401).")
        if resp.status_code == 403:
            raise PermissionError("Jenkins permission denied or CSRF crumb required (403).")
        if resp.status_code == 404:
            raise FileNotFoundError(f"Jenkins resource not found: {path}")
        if resp.status_code == 429:
            raise RuntimeError("Jenkins rate limit exceeded (429).")
        resp.raise_for_status()
        return resp

    def inspect_controller(self) -> dict[str, Any]:
        resp = self._request("GET", "/api/json", params={"tree": "mode,nodeDescription,jobs[name,url,_class]"})
        data = resp.json()
        return {
            "controller_url": self.controller_url,
            "version": resp.headers.get("X-Jenkins", "unknown"),
            "mode": data.get("mode", "NORMAL"),
            "node_description": data.get("nodeDescription", ""),
            "jobs": data.get("jobs", []),
        }

    def list_jobs(self, folder_path: str = "", limit: int = 30) -> list[dict[str, Any]]:
        prefix = encode_jenkins_job_path(folder_path) if folder_path.strip() else ""
        resp = self._request("GET", f"{prefix}/api/json", params={"tree": "jobs[name,fullName,color,buildable,_class]"})
        return list(resp.json().get("jobs", []))[:limit]

    def inspect_job(self, job_path: str) -> dict[str, Any]:
        ep = encode_jenkins_job_path(job_path)
        data = self._request("GET", f"{ep}/api/json").json()
        xml_resp = self._request("GET", f"{ep}/config.xml")
        root = validate_safe_jenkins_xml(xml_resp.text)
        cfg_fp = hashlib.sha256(ET.tostring(root, encoding="utf-8")).hexdigest()
        params: list[dict[str, Any]] = []
        for prop in data.get("property", []):
            for pd in prop.get("parameterDefinitions", []) or []:
                ptype_raw = (pd.get("type") or "").lower()
                ptype = "boolean" if "boolean" in ptype_raw else ("choice" if "choice" in ptype_raw else ("password" if "password" in ptype_raw else "string"))
                params.append({
                    "name": pd["name"],
                    "type": ptype,
                    "choices": pd.get("choices", []),
                    "default": None if ptype == "password" else (pd.get("defaultParameterValue") or {}).get("value"),
                    "required": True,
                })
        return {
            "job_path": job_path,
            "job_type": data.get("_class", "WorkflowJob"),
            "buildable": bool(data.get("buildable", True)),
            "config_fingerprint": cfg_fp,
            "jenkinsfile_path": data.get("scriptPath", "Jenkinsfile"),
            "scm_url": data.get("scmUrl"),
            "agent_label": data.get("agentLabel"),
            "parameters": params,
        }

    def list_builds(self, job_path: str, limit: int = 20) -> list[dict[str, Any]]:
        ep = encode_jenkins_job_path(job_path)
        data = self._request("GET", f"{ep}/api/json", params={"tree": f"builds[number,url,result,building,timestamp,duration]{{0,{limit}}}"}).json()
        return list(data.get("builds", []))[:limit]

    def inspect_build(self, job_path: str, build_number: int) -> dict[str, Any]:
        ep = encode_jenkins_job_path(job_path)
        return self._request("GET", f"{ep}/{build_number}/api/json").json()

    def read_progressive_logs(self, job_path: str, build_number: int, start_offset: int = 0) -> dict[str, Any]:
        ep = encode_jenkins_job_path(job_path)
        resp = self._request("GET", f"{ep}/{build_number}/logText/progressiveText", params={"start": start_offset})
        next_off = int(resp.headers.get("X-Text-Size", start_offset + len(resp.text.encode("utf-8"))))
        has_more = resp.headers.get("X-More-Data", "false").lower() == "true"
        return {"text": resp.text, "next_offset": next_off, "has_more": has_more}

    def inspect_test_report(self, job_path: str, build_number: int) -> dict[str, Any] | None:
        ep = encode_jenkins_job_path(job_path)
        try:
            return self._request("GET", f"{ep}/{build_number}/testReport/api/json").json()
        except FileNotFoundError:
            return None

    def trigger_build(self, job_path: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        ep = encode_jenkins_job_path(job_path)
        if parameters:
            resp = self._request("POST", f"{ep}/buildWithParameters", params=parameters)
        else:
            resp = self._request("POST", f"{ep}/build")
        loc = resp.headers.get("Location", "")
        m = re.search(r"/queue/item/(\d+)", loc)
        return {"accepted": True, "queue_id": int(m.group(1)) if m else None, "location": loc}

    def inspect_queue_item(self, queue_id: int) -> dict[str, Any]:
        return self._request("GET", f"/queue/item/{queue_id}/api/json").json()

    def cancel_queue_item(self, queue_id: int) -> dict[str, Any]:
        self._request("POST", "/queue/cancelItem", params={"id": queue_id})
        return {"accepted": True, "queue_id": queue_id}

    def stop_build(self, job_path: str, build_number: int) -> dict[str, Any]:
        ep = encode_jenkins_job_path(job_path)
        self._request("POST", f"{ep}/{build_number}/stop")
        return {"accepted": True, "build_number": build_number}


class StatefulJenkinsHttpHarness(httpx.BaseTransport):
    """Controlled stateful Jenkins HTTP transport simulator for real HTTP client verification."""

    def __init__(
        self,
        *,
        controller_url: str = "http://127.0.0.1:8080",
        expected_username: str = "mercurivops-ci",
        expected_token: str = "jenkins-test-token",
    ):
        self.controller_url = controller_url.rstrip("/")
        self.expected_auth = "Basic " + base64.b64encode(f"{expected_username}:{expected_token}".encode()).decode("ascii")
        self.permissions: set[str] = {"Overall/Read", "Job/Read", "Job/Build", "Job/Cancel"}
        self.jobs: dict[str, dict[str, Any]] = {
            "example-api/CI": {
                "name": "CI",
                "fullName": "example-api/CI",
                "_class": "org.jenkinsci.plugins.workflow.job.WorkflowJob",
                "buildable": True,
                "scriptPath": "Jenkinsfile",
                "scmUrl": "https://github.com/sandbox/example-api",
                "agentLabel": "linux-worker",
                "config_xml": "<flow-definition><scriptPath>Jenkinsfile</scriptPath><version>1</version></flow-definition>",
                "property": [
                    {
                        "parameterDefinitions": [
                            {"name": "ENVIRONMENT", "type": "ChoiceParameterDefinition", "choices": ["test", "staging"], "defaultParameterValue": {"value": "test"}},
                            {"name": "GIT_COMMIT", "type": "StringParameterDefinition", "defaultParameterValue": {"value": "a31e9f2c1b4d"}},
                        ]
                    }
                ],
                "artifacts": [{"fileName": "dist/report.json", "relativePath": "dist/report.json", "size": 512}],
            }
        }
        self.queue: dict[int, dict[str, Any]] = {}
        self.builds: dict[str, dict[int, dict[str, Any]]] = {"example-api/CI": {}}
        self.logs: dict[tuple[str, int], str] = {}
        self.tests: dict[tuple[str, int], dict[str, Any]] = {}
        self.next_queue_id = 301
        self.next_build_num = 43
        self.requests: list[dict[str, Any]] = []
        self.inject_failure: str | None = None
        self.revoked = False

    def _resp(self, status: int, data: Any = None, *, headers: dict[str, str] | None = None, text: str | None = None) -> httpx.Response:
        h = {"X-Jenkins": "2.479.2", **(headers or {})}
        if text is not None:
            return httpx.Response(status, text=text, headers=h)
        return httpx.Response(status, json=data, headers=h)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        self.requests.append({"method": method, "path": path, "query": str(request.url.query)})

        if self.revoked or request.headers.get("Authorization") != self.expected_auth:
            return self._resp(401, {"error": "Unauthorized"})
        if self.inject_failure == "unavailable":
            return self._resp(503, {"error": "Controller unavailable"})
        if self.inject_failure == "rate_limit":
            return self._resp(429, {"error": "Rate limited"})

        if path == "/api/json":
            return self._resp(200, {"mode": "NORMAL", "nodeDescription": "Controlled Jenkins Harness", "jobs": [{"name": "example-api/CI", "fullName": "example-api/CI", "buildable": True}]})

        if path == "/queue/cancelItem":
            if "Job/Cancel" not in self.permissions:
                return self._resp(403, {"error": "Missing Job/Cancel"})
            qid = int(request.url.params.get("id", "0"))
            q = self.queue.get(qid)
            if not q:
                return self._resp(404, {"error": "Queue item not found"})
            if self.inject_failure == "queue_already_started_race":
                self.inject_failure = None
                bnum = self._assign_build("example-api/CI", q)
                q["executable"] = {"number": bnum, "url": f"{self.controller_url}/job/example-api/job/CI/{bnum}/"}
                return self._resp(409, {"error": "Queue item already started"})
            q["cancelled"] = True
            return self._resp(204, text="")

        m_q = re.match(r"^/queue/item/(\d+)/api/json$", path)
        if m_q:
            qid = int(m_q.group(1))
            q = self.queue.get(qid)
            if not q:
                return self._resp(404, {"error": "Queue item not found"})
            if not q.get("cancelled") and not q.get("executable") and q.get("auto_assign", True):
                bnum = self._assign_build(q["job_path"], q)
                q["executable"] = {"number": bnum, "url": f"{self.controller_url}/job/example-api/job/CI/{bnum}/"}
            return self._resp(200, q)

        # Decode /job/<seg>/job/<seg>/...
        if path.startswith("/job/"):
            parts = [unquote(p) for p in path.split("/") if p]
            segs: list[str] = []
            idx = 0
            while idx + 1 < len(parts) and parts[idx] == "job":
                segs.append(parts[idx + 1])
                idx += 2
            job_path = "/".join(segs)
            tail = "/" + "/".join(parts[idx:])
            job = self.jobs.get(job_path)
            if not job:
                return self._resp(404, {"error": f"Job {job_path} not found"})

            if tail == "/api/json":
                builds = sorted(self.builds[job_path].values(), key=lambda b: b["number"], reverse=True)
                return self._resp(200, {**job, "builds": builds})
            if tail == "/config.xml":
                return self._resp(200, text=job["config_xml"])
            if tail in {"/build", "/buildWithParameters"}:
                if "Job/Build" not in self.permissions:
                    return self._resp(403, {"error": "Missing Job/Build"})
                params = dict(request.url.params)
                qid = self.next_queue_id
                self.next_queue_id += 1
                self.queue[qid] = {
                    "id": qid,
                    "job_path": job_path,
                    "why": "Waiting for next available executor",
                    "blocked": False,
                    "buildable": True,
                    "cancelled": False,
                    "parameters": params,
                    "auto_assign": self.inject_failure != "stay_queued",
                }
                if self.inject_failure == "ambiguous_multiple_builds":
                    self.inject_failure = None
                    self._assign_build(job_path, {"parameters": params})
                    self._assign_build(job_path, {"parameters": params})
                if self.inject_failure == "lost_trigger_response":
                    self.inject_failure = None
                    raise httpx.ReadTimeout("Simulated lost HTTP trigger response.")
                return self._resp(201, text="", headers={"Location": f"{self.controller_url}/queue/item/{qid}/"})

            m_b = re.match(r"^/(\d+)(/.*)$", tail)
            if m_b:
                bnum = int(m_b.group(1))
                btail = m_b.group(2)
                bld = self.builds[job_path].get(bnum)
                if not bld:
                    return self._resp(404, {"error": "Build not found"})
                if btail == "/api/json":
                    return self._resp(200, bld)
                if btail == "/logText/progressiveText":
                    log_txt = self.logs.get((job_path, bnum), "Started by user\nRunning pytest -q\n4 passed in 0.35s\nFinished: SUCCESS\n")
                    start = int(request.url.params.get("start", "0"))
                    sliced = log_txt.encode("utf-8")[start:].decode("utf-8", errors="ignore")
                    return self._resp(200, text=sliced, headers={"X-Text-Size": str(len(log_txt.encode("utf-8"))), "X-More-Data": "false"})
                if btail == "/testReport/api/json":
                    rep = self.tests.get((job_path, bnum))
                    return self._resp(200, rep) if rep else self._resp(404, {"error": "No test report"})
                if btail == "/stop":
                    if "Job/Cancel" not in self.permissions:
                        return self._resp(403, {"error": "Missing Job/Cancel"})
                    bld["building"] = False
                    bld["result"] = "ABORTED"
                    if self.inject_failure == "lost_cancel_response":
                        self.inject_failure = None
                        raise httpx.ReadTimeout("Simulated lost cancel response.")
                    return self._resp(200, text="")

        return self._resp(404, {"error": f"Unhandled path {path}"})

    def _assign_build(self, job_path: str, q: dict[str, Any]) -> int:
        bnum = self.next_build_num
        self.next_build_num += 1
        params = q.get("parameters", {})
        result = "SUCCESS"
        if self.inject_failure == "unstable_with_failed_tests":
            self.inject_failure = None
            result = "UNSTABLE"
            self.tests[(job_path, bnum)] = {
                "totalCount": 10,
                "failCount": 2,
                "skipCount": 0,
                "suites": [{"cases": [{"name": "test_auth_scope", "status": "FAILED"}, {"name": "test_csrf_check", "status": "FAILED"}]}],
            }
        elif self.inject_failure == "failed_build":
            self.inject_failure = None
            result = "FAILURE"
            self.logs[(job_path, bnum)] = "Started by user\nModuleNotFoundError: No module named 'fastapi'\nFinished: FAILURE\n"
        else:
            self.tests[(job_path, bnum)] = {"totalCount": 4, "failCount": 0, "skipCount": 0, "suites": [{"cases": []}]}
        self.builds[job_path][bnum] = {
            "number": bnum,
            "url": f"{self.controller_url}/job/example-api/job/CI/{bnum}/",
            "building": self.inject_failure == "keep_running",
            "result": None if self.inject_failure == "keep_running" else result,
            "duration": 420,
            "timestamp": int(time.time() * 1000),
            "actions": [{"parameters": [{"name": k, "value": v} for k, v in params.items()]}],
            "artifacts": self.jobs[job_path]["artifacts"],
            "source_revision": params.get("GIT_COMMIT"),
        }
        return bnum


def prepare_jenkins_build_proposal(
    *,
    workspace_id: str,
    project_id: str,
    connector_instance_id: str,
    connection_revision: int = 1,
    client: LiveJenkinsHttpClient,
    job_path: str,
    parameters: dict[str, Any] | None = None,
    source_revision: str | None = None,
    jenkinsfile_text: str = "",
    ttl_seconds: int = 1800,
) -> JenkinsBuildProposal:
    """Inspect job config, validate parameters strictly, and create a digest-bound build proposal."""
    job = client.inspect_job(job_path)
    if not job.get("buildable", True):
        raise ValueError(f"Jenkins job '{job_path}' is not buildable.")
    validated_params = validate_build_parameters(parameters or {}, job.get("parameters", []))
    effects = classify_jenkinsfile_effects(jenkinsfile_text) if jenkinsfile_text else {"effects": ["reviewed_job_build"], "consequential": False}
    digest_payload = {
        "workspace_id": workspace_id,
        "project_id": project_id,
        "controller_url": client.controller_url,
        "job_path": job_path,
        "config_fingerprint": job["config_fingerprint"],
        "source_revision": source_revision,
        "parameters": validated_params,
    }
    return JenkinsBuildProposal(
        proposal_id=f"jkp_{uuid.uuid4().hex[:12]}",
        workspace_id=workspace_id,
        project_id=project_id,
        connector_instance_id=connector_instance_id,
        connection_revision=connection_revision,
        controller_url=client.controller_url,
        job_path=job_path,
        config_fingerprint=job["config_fingerprint"],
        source_revision=source_revision,
        parameters=validated_params,
        expected_effects=effects,
        proposal_digest=_canonical_digest(digest_payload),
        expires_at=int(time.time()) + ttl_seconds,
    )


def issue_jenkins_approval(
    proposal: JenkinsBuildProposal,
    *,
    actor_id: str,
    actor_role: str,
    approved_operations: list[str],
    ttl_seconds: int = 900,
) -> JenkinsApprovalEnvelope:
    """Issue a canonical owner/admin approval envelope bound to exact Jenkins proposal digest."""
    if actor_role not in {"owner", "admin"}:
        raise PermissionError("Only workspace owner/admin may approve external Jenkins operations.")
    if actor_id.startswith("agent:") or actor_id == "model":
        raise PermissionError("Agent/model cannot self-approve external Jenkins operations.")
    now = int(time.time())
    expires_at = min(proposal.expires_at, now + ttl_seconds)
    payload = {
        "workspace_id": proposal.workspace_id,
        "project_id": proposal.project_id,
        "controller_url": proposal.controller_url,
        "job_path": proposal.job_path,
        "config_fingerprint": proposal.config_fingerprint,
        "proposal_id": proposal.proposal_id,
        "proposal_digest": proposal.proposal_digest,
        "approved_operations": sorted(set(approved_operations)),
        "expires_at": expires_at,
    }
    return JenkinsApprovalEnvelope(
        approval_id=f"jka_{uuid.uuid4().hex[:12]}",
        workspace_id=proposal.workspace_id,
        project_id=proposal.project_id,
        controller_url=proposal.controller_url,
        job_path=proposal.job_path,
        config_fingerprint=proposal.config_fingerprint,
        actor_id=actor_id,
        actor_role=actor_role,
        proposal_id=proposal.proposal_id,
        proposal_digest=proposal.proposal_digest,
        approved_operations=sorted(set(approved_operations)),
        expires_at=expires_at,
        approval_digest=_canonical_digest(payload),
    )


class JenkinsExecutionEngine:
    """Enforces M40 policy, config-drift detection, queue correlation, verification & reconciliation."""

    def __init__(self, client: LiveJenkinsHttpClient):
        self.client = client
        self._lock = threading.RLock()
        self.receipts: dict[str, JenkinsOperationReceipt] = {}

    def _authorize(
        self,
        *,
        operation_type: str,
        proposal: JenkinsBuildProposal,
        approval: JenkinsApprovalEnvelope | None,
        kill_switch_state: str,
        max_autonomy: str,
        revoked: bool,
        now: int | None = None,
    ) -> JenkinsApprovalEnvelope:
        cur = now if now is not None else int(time.time())
        if revoked:
            raise PermissionError("Jenkins connection grant is revoked.")
        if approval is None:
            raise PermissionError(f"Explicit approval required for {operation_type}.")
        if (
            approval.workspace_id != proposal.workspace_id
            or approval.project_id != proposal.project_id
            or approval.controller_url != proposal.controller_url
            or approval.job_path != proposal.job_path
        ):
            raise PermissionError("Approval scope mismatch with Jenkins controller/job.")
        if operation_type not in approval.approved_operations:
            raise PermissionError(f"Approval does not authorize '{operation_type}'.")
        decision = policy.evaluate(
            action="github.branch_pr",
            actor_role=approval.actor_role,
            plan_approved=True,
            digest_matches=approval.proposal_digest == proposal.proposal_digest,
            approval_expired=cur >= approval.expires_at or cur >= proposal.expires_at,
            kill_switch_state=kill_switch_state,
            max_autonomy=max_autonomy,
        )
        if not decision.allowed or decision.effective_autonomy not in {"L2", "L3", "L4"}:
            raise PermissionError(decision.reason)
        return approval

    def inspect_controller(self) -> ControllerInspectResult:
        data = self.client.inspect_controller()
        return ControllerInspectResult(controller_url=data["controller_url"], version=data["version"], mode=data["mode"], node_description=data["node_description"])

    def list_jobs(self, folder_path: str = "", limit: int = 30) -> JobsListResult:
        return JobsListResult(folder_path=folder_path, jobs=self.client.list_jobs(folder_path, limit))

    def inspect_job(self, job_path: str) -> JobInspectResult:
        return JobInspectResult(**self.client.inspect_job(job_path))

    def list_builds(self, job_path: str, limit: int = 20) -> BuildsListResult:
        return BuildsListResult(job_path=job_path, builds=self.client.list_builds(job_path, limit))

    def inspect_build(self, job_path: str, build_number: int) -> BuildInspectResult:
        b = self.client.inspect_build(job_path, build_number)
        res = b.get("result")
        norm = "RUNNING" if b.get("building") else JENKINS_STATE_MAP.get(res, "UNKNOWN")
        params: dict[str, Any] = {}
        for act in b.get("actions", []):
            for p in act.get("parameters", []) or []:
                params[p["name"]] = p.get("value")
        return BuildInspectResult(
            job_path=job_path,
            build_number=int(b["number"]),
            building=bool(b.get("building", False)),
            result=res,
            normalized_state=norm,
            duration_ms=int(b.get("duration", 0)),
            timestamp_ms=int(b.get("timestamp", 0)),
            source_revision=b.get("source_revision") or params.get("GIT_COMMIT"),
            parameters=params,
            url=b.get("url", ""),
        )

    def read_logs(self, job_path: str, build_number: int, start_offset: int = 0, max_bytes: int = 16_384) -> BuildLogsResult:
        raw = self.client.read_progressive_logs(job_path, build_number, start_offset)
        excerpt, redacted, truncated = redact_ci_logs(raw["text"], max_bytes=max_bytes)
        return BuildLogsResult(
            job_path=job_path,
            build_number=build_number,
            start_offset=start_offset,
            next_offset=raw["next_offset"],
            has_more=raw["has_more"],
            redacted_count=redacted,
            truncated=truncated,
            excerpt=excerpt,
        )

    def inspect_tests(self, job_path: str, build_number: int) -> BuildTestsResult:
        rep = self.client.inspect_test_report(job_path, build_number)
        if rep is None:
            return BuildTestsResult(job_path=job_path, build_number=build_number, available=False)
        total = int(rep.get("totalCount", 0))
        failed = int(rep.get("failCount", 0))
        skipped = int(rep.get("skipCount", 0))
        passed = max(0, total - failed - skipped)
        failed_names = [
            c["name"]
            for s in rep.get("suites", [])
            for c in s.get("cases", [])
            if c.get("status") in {"FAILED", "REGRESSION"}
        ]
        return BuildTestsResult(job_path=job_path, build_number=build_number, available=True, total=total, passed=passed, failed=failed, skipped=skipped, failed_cases=failed_names)

    def inspect_artifacts(self, job_path: str, build_number: int) -> BuildArtifactsResult:
        b = self.client.inspect_build(job_path, build_number)
        return BuildArtifactsResult(job_path=job_path, build_number=build_number, artifacts=list(b.get("artifacts", [])))

    def inspect_queue(self, queue_id: int) -> QueueInspectResult:
        q = self.client.inspect_queue_item(queue_id)
        if q.get("cancelled"):
            st: Literal["waiting", "blocked", "buildable", "assigned", "cancelled", "unknown", "expired"] = "cancelled"
        elif q.get("executable"):
            st = "assigned"
        elif q.get("blocked"):
            st = "blocked"
        elif q.get("buildable"):
            st = "buildable"
        else:
            st = "waiting"
        exe = q.get("executable") or {}
        return QueueInspectResult(queue_id=queue_id, state=st, build_number=exe.get("number"), build_url=exe.get("url"), why=q.get("why", ""))

    def schedule_build(
        self,
        *,
        proposal: JenkinsBuildProposal,
        approval: JenkinsApprovalEnvelope | None,
        operation_id: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        revoked: bool = False,
        now: int | None = None,
    ) -> BuildScheduleResult:
        with self._lock:
            p_digest = _canonical_digest({"op": "jenkins.build.schedule", "proposal_digest": proposal.proposal_digest})
            if (prev := self.receipts.get(operation_id)) is not None:
                if prev.params_digest != p_digest:
                    raise ValueError(f"Operation '{operation_id}' already exists with different parameters.")
                return BuildScheduleResult(
                    operation_id=operation_id, job_path=proposal.job_path,
                    queue_id=prev.queue_id, build_number=prev.build_number,
                    state=prev.state, verified=prev.state == "SUCCEEDED",
                )
            env = self._authorize(
                operation_type="jenkins.build.schedule", proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, revoked=revoked, now=now,
            )
            # Config drift check before dispatch
            current_job = self.client.inspect_job(proposal.job_path)
            if current_job["config_fingerprint"] != proposal.config_fingerprint:
                raise ValueError("Jenkins job configuration changed after approval; re-review required.")
            if proposal.expected_effects.get("consequential"):
                raise PermissionError("Consequential/deployment Jenkins jobs are blocked in M51.")

            try:
                trig = self.client.trigger_build(proposal.job_path, proposal.parameters or None)
            except (TimeoutError, httpx.ReadTimeout):
                # Reconcile without blind retry
                self.receipts[operation_id] = JenkinsOperationReceipt(
                    operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                    controller_url=proposal.controller_url, job_path=proposal.job_path, operation_type="jenkins.build.schedule",
                    params_digest=p_digest, config_fingerprint=proposal.config_fingerprint,
                    approval_digest=env.approval_digest, state="RECONCILIATION_REQUIRED",
                    reconciliation={"reason": "lost_trigger_response_no_blind_retry"},
                )
                return BuildScheduleResult(operation_id=operation_id, job_path=proposal.job_path, state="RECONCILIATION_REQUIRED", verified=False)

            qid = trig.get("queue_id")
            bnum: int | None = None
            state: ProviderOperationState = "QUEUED"
            verified = False
            if qid is not None:
                q_res = self.inspect_queue(qid)
                bnum = q_res.build_number
                if bnum is not None:
                    bld = self.inspect_build(proposal.job_path, bnum)
                    if bld.normalized_state == "SUCCEEDED":
                        tests = self.inspect_tests(proposal.job_path, bnum)
                        if tests.available and tests.failed > 0:
                            state = "FAILED"
                        else:
                            state = "SUCCEEDED"
                            verified = True
                    elif bld.normalized_state in {"FAILED", "CANCELLED"}:
                        state = bld.normalized_state  # type: ignore[assignment]
                    elif bld.normalized_state == "UNSTABLE":
                        state = "FAILED"
                    else:
                        state = "DISPATCHED"

            self.receipts[operation_id] = JenkinsOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                controller_url=proposal.controller_url, job_path=proposal.job_path, operation_type="jenkins.build.schedule",
                params_digest=p_digest, config_fingerprint=proposal.config_fingerprint,
                approval_digest=env.approval_digest, state=state, queue_id=qid, build_number=bnum,
                external_refs={"queue_id": qid, "build_number": bnum},
                verification={"verified": verified},
            )
            return BuildScheduleResult(operation_id=operation_id, job_path=proposal.job_path, queue_id=qid, build_number=bnum, state=state, verified=verified)

    def cancel_queue_or_stop_build(
        self,
        *,
        action: Literal["queue_cancel", "build_stop"],
        proposal: JenkinsBuildProposal,
        approval: JenkinsApprovalEnvelope | None,
        operation_id: str,
        queue_id: int | None = None,
        build_number: int | None = None,
        kill_switch_state: str = "normal",
        max_autonomy: str = "L2",
        revoked: bool = False,
        now: int | None = None,
    ) -> CancelBuildOrQueueResult:
        op_type = "jenkins.queue.cancel" if action == "queue_cancel" else "jenkins.build.stop"
        with self._lock:
            p_digest = _canonical_digest({"op": op_type, "queue_id": queue_id, "build_number": build_number})
            env = self._authorize(
                operation_type=op_type, proposal=proposal, approval=approval,
                kill_switch_state=kill_switch_state, max_autonomy=max_autonomy, revoked=revoked, now=now,
            )
            if action == "queue_cancel":
                if queue_id is None:
                    raise ValueError("queue_id is required for queue cancellation.")
                try:
                    self.client.cancel_queue_item(queue_id)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 409:
                        q_res = self.inspect_queue(queue_id)
                        return CancelBuildOrQueueResult(
                            operation_id=operation_id, state="RECONCILIATION_REQUIRED", verified=False,
                            requires_build_abort=True, build_number=q_res.build_number,
                        )
                    raise
                q_after = self.inspect_queue(queue_id)
                ok = q_after.state == "cancelled"
                st: ProviderOperationState = "CANCELLED" if ok else "RECONCILIATION_REQUIRED"
                self.receipts[operation_id] = JenkinsOperationReceipt(
                    operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                    controller_url=proposal.controller_url, job_path=proposal.job_path, operation_type=op_type,
                    params_digest=p_digest, config_fingerprint=proposal.config_fingerprint, approval_digest=env.approval_digest,
                    state=st, queue_id=queue_id, verification={"verified": ok},
                )
                return CancelBuildOrQueueResult(operation_id=operation_id, state=st, verified=ok)

            if build_number is None:
                raise ValueError("build_number is required for build stop.")
            try:
                self.client.stop_build(proposal.job_path, build_number)
            except (TimeoutError, httpx.ReadTimeout):
                pass
            b_after = self.inspect_build(proposal.job_path, build_number)
            ok = b_after.normalized_state == "CANCELLED"
            st = "CANCELLED" if ok else "RECONCILIATION_REQUIRED"
            self.receipts[operation_id] = JenkinsOperationReceipt(
                operation_id=operation_id, workspace_id=proposal.workspace_id, project_id=proposal.project_id,
                controller_url=proposal.controller_url, job_path=proposal.job_path, operation_type=op_type,
                params_digest=p_digest, config_fingerprint=proposal.config_fingerprint, approval_digest=env.approval_digest,
                state=st, build_number=build_number, verification={"verified": ok},
            )
            return CancelBuildOrQueueResult(operation_id=operation_id, state=st, verified=ok, build_number=build_number)


def triage_jenkins_failure(
    *,
    job_path: str,
    build_number: int,
    log_excerpt: str,
    test_result: BuildTestsResult | None = None,
    jenkinsfile_text: str = "",
) -> JenkinsFailureTriageResult:
    """Evidence-grounded Jenkins failure diagnosis distinguishing observed errors from inferred causes."""
    lines = [ln.strip() for ln in log_excerpt.splitlines() if ln.strip()]
    err_line = next((ln for ln in lines if any(k in ln.lower() for k in ("error", "failed", "modulenotfounderror", "exception"))), lines[-1] if lines else "No error excerpt.")
    if test_result and test_result.failed > 0:
        cat = "test_failure"
    elif "modulenotfounderror" in err_line.lower() or "importerror" in err_line.lower():
        cat = "dependency_installation_failure"
    elif "aborted" in err_line.lower():
        cat = "user_cancellation"
    else:
        cat = "unknown_failure"
    repairs: dict[str, str] = {}
    if cat == "dependency_installation_failure" and jenkinsfile_text and "pytest -q" in jenkinsfile_text:
        repairs["Jenkinsfile"] = jenkinsfile_text.replace("pytest -q", "python -m pytest -q")
    return JenkinsFailureTriageResult(
        job_path=job_path,
        build_number=build_number,
        failure_category=cat,
        observed_error=err_line[:500],
        inferred_explanation=f"Observed {cat} in Jenkins build #{build_number}; root cause requires verified corrective build.",
        confirmed_root_cause=None,
        failed_test_names=test_result.failed_cases if test_result else [],
        unresolved_information=["Subsequent corrective verification build has not yet executed."],
        proposed_repair_files=repairs,
    )


def export_m52_handoff(
    *,
    workspace_id: str,
    project_id: str,
    external_blockers: list[str] | None = None,
) -> M52CIProviderHandoff:
    return M52CIProviderHandoff(
        workspace_id=workspace_id,
        project_id=project_id,
        external_blockers=external_blockers or ["live_github_pr", "live_github_actions", "live_jenkins_controller", "live_jenkins_build", "live_postgresql", "live_hosted_llms"],
    )
