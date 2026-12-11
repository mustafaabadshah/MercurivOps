"""Governed Docker & Podman container build, verification, audit, and registry push engine (M53)."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import BaseModel, Field

from foundation import policy
from foundation.v3.github_engineering import redact_ci_logs

_CONTAINER_SECRET_RE = re.compile(
    r"(?:(?:DOCKER_PASSWORD|REGISTRY_TOKEN|GHCR_TOKEN|NPM_TOKEN|AWS_SECRET_ACCESS_KEY)\s*=\s*\S+|Authorization:\s*(?:Bearer|Basic)\s+\S+)",
    re.IGNORECASE,
)


def _utcnow() -> str:
    return datetime.now(UTC).isoformat()


def _stable_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _redact_container_logs(raw_log: str, *, max_bytes: int = 8192) -> tuple[str, int, bool]:
    cleaned, count, truncated = redact_ci_logs(raw_log, max_bytes=max_bytes)
    extra = 0

    def _sub(_m: re.Match[str]) -> str:
        nonlocal extra
        extra += 1
        return "[REDACTED]"

    cleaned = _CONTAINER_SECRET_RE.sub(_sub, cleaned)
    return cleaned, count + extra, truncated


def validate_safe_build_context_path(path: str) -> str:
    norm = path.replace("\\", "/").strip()
    if not norm or norm.startswith("/") or ".." in PurePosixPath(norm).parts:
        raise ValueError(f"Unsafe container build context path rejected: '{path}'")
    return norm


def verify_build_context_tree(workspace_root: str | Any, context_rel: str) -> dict[str, str]:
    """Verify build context containment, reject symlinks/junctions, and return SHA-256 manifest."""
    from pathlib import Path

    root = Path(workspace_root).resolve(strict=True)
    clean_rel = validate_safe_build_context_path(context_rel)
    ctx_dir = (root / clean_rel).resolve()
    try:
        ctx_dir.relative_to(root)
    except ValueError:
        raise ValueError(f"Build context '{context_rel}' escapes workspace root.") from None
    if ctx_dir.is_symlink():
        raise ValueError(f"Symlink/junction build context rejected: '{context_rel}'.")
    manifest: dict[str, str] = {}
    if ctx_dir.is_dir():
        for entry in sorted(ctx_dir.rglob("*")):
            if entry.is_symlink():
                raise ValueError(f"Symlink/junction inside build context rejected: '{entry.name}'.")
            if entry.is_file():
                rel = entry.relative_to(ctx_dir).as_posix()
                manifest[rel] = hashlib.sha256(entry.read_bytes()).hexdigest()
    return manifest


def validate_registry_target(target: str, *, allow_insecure_test_transport: bool = False) -> str:
    cleaned = target.strip()
    if not cleaned or "@" in cleaned.split("/")[0] or "://" in cleaned:
        raise ValueError(f"Invalid container registry reference: '{target}'")
    parts = cleaned.split("/")
    if len(parts) < 2 or not parts[0] or any(c.isspace() for c in cleaned):
        raise ValueError(f"Container push target must include registry host and repository: '{target}'")
    host = parts[0].split(":")[0].lower()
    if not allow_insecure_test_transport:
        if host in {"localhost", "metadata.google.internal"} or host.endswith(".local"):
            raise ValueError(f"Blocked internal container registry host '{host}'.")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"Blocked private or loopback registry IP '{host}'.")
        except ValueError as exc:
            if "Blocked" in str(exc):
                raise
    return cleaned


class ContainerAuditFinding(BaseModel):
    rule_id: str
    severity: Literal["HIGH", "MEDIUM", "LOW"]
    message: str
    line_hint: int | None = None


class ContainerRuntimeInfo(BaseModel):
    runtime_kind: Literal["docker", "podman"]
    available: bool
    version: str
    rootless: bool = False
    details: str = ""


class ContainerImageReference(BaseModel):
    runtime_kind: Literal["docker", "podman"]
    image_tag: str
    digest: str
    size_bytes: int
    user: str = "root"
    entrypoint: list[str] = Field(default_factory=list)
    exposed_ports: list[str] = Field(default_factory=list)
    layers_count: int = 1


class ContainerBuildProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    runtime_kind: Literal["docker", "podman"] = "docker"
    context_path: str = "."
    dockerfile_path: str = "Dockerfile"
    image_tag: str
    build_args: dict[str, str] = Field(default_factory=dict)
    digest: str
    summary: str


class ContainerPushProposal(BaseModel):
    proposal_id: str
    workspace_id: str
    project_id: str
    runtime_kind: Literal["docker", "podman"] = "docker"
    source_image_tag: str
    source_digest: str
    target_registry_ref: str
    digest: str
    summary: str


class ContainerApprovalEnvelope(BaseModel):
    proposal_id: str
    proposal_digest: str
    approved_by: str
    approver_role: str
    decision_id: str
    approved_at: str


class ContainerBuildVerification(BaseModel):
    operation_id: str
    runtime_kind: Literal["docker", "podman"]
    state: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED", "BLOCKED"]
    verified: bool
    image_tag: str
    digest: str | None = None
    non_root_user: bool = False
    build_id: str
    evidence_summary: str


class ContainerPushVerification(BaseModel):
    operation_id: str
    runtime_kind: Literal["docker", "podman"]
    state: Literal["SUCCEEDED", "FAILED", "RECONCILIATION_REQUIRED", "BLOCKED"]
    verified: bool
    target_registry_ref: str
    pushed_digest: str | None = None
    evidence_summary: str


class ContainerTriageResult(BaseModel):
    build_id: str
    failure_category: str
    root_cause_summary: str
    recommended_fix: str
    evidence_excerpt: str


def audit_dockerfile(content: str) -> list[ContainerAuditFinding]:
    findings: list[ContainerAuditFinding] = []
    has_user = False
    for idx, raw_line in enumerate(content.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        upper = line.upper()
        if upper.startswith("FROM "):
            base = line[5:].strip().split()[0]
            if base.endswith(":latest") or (":" not in base and "@" not in base and base.lower() != "scratch"):
                findings.append(ContainerAuditFinding(
                    rule_id="DF001_UNPINNED_BASE",
                    severity="MEDIUM",
                    message=f"Base image '{base}' should pin a specific version tag or sha256 digest.",
                    line_hint=idx,
                ))
        elif upper.startswith("USER "):
            user_val = line[5:].strip().lower()
            if user_val not in {"root", "0", "0:0"}:
                has_user = True
            else:
                findings.append(ContainerAuditFinding(
                    rule_id="DF002_ROOT_USER",
                    severity="HIGH",
                    message="Container explicitly sets USER root; use a non-root user.",
                    line_hint=idx,
                ))
        elif upper.startswith("ADD ") and ("http://" in line.lower() or "https://" in line.lower()):
            findings.append(ContainerAuditFinding(
                rule_id="DF003_REMOTE_ADD",
                severity="MEDIUM",
                message="Avoid remote URLs in ADD; verify checksums explicitly with curl/COPY.",
                line_hint=idx,
            ))
        elif upper.startswith(("ENV ", "ARG ")) and any(k in upper for k in ("PASSWORD", "SECRET", "TOKEN", "API_KEY")):
            findings.append(ContainerAuditFinding(
                rule_id="DF004_SECRET_IN_LAYER",
                severity="HIGH",
                message="Potential secret baked into Dockerfile ENV/ARG; use runtime secret injection instead.",
                line_hint=idx,
            ))
    if not has_user:
        findings.append(ContainerAuditFinding(
            rule_id="DF005_MISSING_NON_ROOT_USER",
            severity="HIGH",
            message="Dockerfile does not specify a non-root USER instruction.",
            line_hint=None,
        ))
    return findings


def audit_compose_yaml(content: str) -> list[ContainerAuditFinding]:
    findings: list[ContainerAuditFinding] = []
    for idx, raw_line in enumerate(content.splitlines(), start=1):
        low = raw_line.strip().lower()
        if not low or low.startswith("#"):
            continue
        if "privileged: true" in low:
            findings.append(ContainerAuditFinding(
                rule_id="DC001_PRIVILEGED",
                severity="HIGH",
                message="Compose service enables privileged: true.",
                line_hint=idx,
            ))
        if "network_mode: host" in low or "pid: host" in low:
            findings.append(ContainerAuditFinding(
                rule_id="DC002_HOST_NAMESPACE",
                severity="HIGH",
                message="Compose service shares host network or PID namespace.",
                line_hint=idx,
            ))
        if "/var/run/docker.sock" in low:
            findings.append(ContainerAuditFinding(
                rule_id="DC003_DOCKER_SOCK",
                severity="HIGH",
                message="Mounting /var/run/docker.sock grants host-equivalent container daemon access.",
                line_hint=idx,
            ))
    return findings


class LiveContainerCliAdapter:
    """Production Docker / Podman CLI adapter executing explicit argv commands (never shell=True)."""

    def __init__(self, *, runtime_kind: Literal["docker", "podman"] = "docker", timeout: float = 120.0):
        self.runtime_kind = runtime_kind
        self.timeout = timeout

    def _binary(self) -> str:
        exe = shutil.which(self.runtime_kind)
        if not exe:
            raise RuntimeError(f"Container runtime '{self.runtime_kind}' CLI is not installed on this host.")
        return exe

    def _run(self, args: list[str]) -> str:
        exe = self._binary()
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=self.timeout, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"{self.runtime_kind} command failed ({proc.returncode}): {(proc.stderr or proc.stdout)[:240]}")
        return proc.stdout

    def inspect_runtime(self) -> ContainerRuntimeInfo:
        try:
            out = self._run(["info", "--format", "{{json .}}"])
            data = json.loads(out)
            ver = str(data.get("ServerVersion") or data.get("version", {}).get("Version") or "unknown")
            secs = [str(s).lower() for s in data.get("SecurityOptions", [])]
            return ContainerRuntimeInfo(
                runtime_kind=self.runtime_kind,
                available=True,
                version=ver,
                rootless=any("rootless" in s for s in secs),
                details=f"{self.runtime_kind} daemon reachable",
            )
        except Exception as exc:
            return ContainerRuntimeInfo(
                runtime_kind=self.runtime_kind,
                available=False,
                version="unavailable",
                rootless=False,
                details=str(exc)[:200],
            )

    def build_image(self, *, context_path: str, dockerfile_path: str, image_tag: str, build_args: dict[str, str]) -> dict[str, Any]:
        args = ["build", "-f", dockerfile_path, "-t", image_tag]
        for k, v in sorted(build_args.items()):
            args.extend(["--build-arg", f"{k}={v}"])
        args.append(context_path)
        out = self._run(args)
        img = self.inspect_image(image_tag)
        return {"build_id": f"bld_{uuid.uuid4().hex[:8]}", "image": img.model_dump(), "log": out}

    def inspect_image(self, image_tag: str) -> ContainerImageReference:
        out = self._run(["image", "inspect", image_tag, "--format", "{{json .}}"])
        parsed = json.loads(out)
        item = parsed[0] if isinstance(parsed, list) else parsed
        cfg = item.get("Config", {})
        digest = str(item.get("Id") or (item.get("RepoDigests") or ["sha256:unknown"])[0])
        return ContainerImageReference(
            runtime_kind=self.runtime_kind,
            image_tag=image_tag,
            digest=digest,
            size_bytes=int(item.get("Size", 0)),
            user=str(cfg.get("User") or "root"),
            entrypoint=list(cfg.get("Entrypoint") or cfg.get("Cmd") or []),
            exposed_ports=sorted(list((cfg.get("ExposedPorts") or {}).keys())),
            layers_count=len(item.get("RootFS", {}).get("Layers", [])),
        )

    def push_image(self, *, source_image_tag: str, target_registry_ref: str) -> dict[str, Any]:
        self._run(["tag", source_image_tag, target_registry_ref])
        out = self._run(["push", target_registry_ref])
        return {"pushed_digest": self.inspect_image(target_registry_ref).digest, "log": out}


class StatefulContainerHarness:
    """Explicitly injected stateful Docker/Podman harness for controlled local verification."""

    def __init__(self, *, runtime_kind: Literal["docker", "podman"] = "docker"):
        self.runtime_kind = runtime_kind
        self.revoked = False
        self.fail_next_build = False
        self.drop_next_response = False
        self.next_build_seq = 1
        self.images: dict[str, ContainerImageReference] = {}
        self.build_logs: dict[str, str] = {}
        self.registry_manifests: dict[str, str] = {}
        self.sboms: dict[str, dict[str, Any]] = {}
        self.build_count = 0
        self.push_count = 0

    def inspect_runtime(self) -> ContainerRuntimeInfo:
        if self.revoked:
            return ContainerRuntimeInfo(runtime_kind=self.runtime_kind, available=False, version="revoked", details="Revoked")
        return ContainerRuntimeInfo(
            runtime_kind=self.runtime_kind,
            available=True,
            version="27.3.1-harness" if self.runtime_kind == "docker" else "5.2.0-podman-harness",
            rootless=(self.runtime_kind == "podman"),
            details=f"Controlled {self.runtime_kind} harness ready",
        )

    def build_image(self, *, context_path: str, dockerfile_path: str, image_tag: str, build_args: dict[str, str]) -> dict[str, Any]:
        if self.revoked:
            raise PermissionError("Container runtime connection is revoked.")
        seq = self.next_build_seq
        self.next_build_seq += 1
        build_id = f"cbld_{seq:03d}"
        if self.fail_next_build:
            self.fail_next_build = False
            self.build_logs[build_id] = (
                "Step 1/4 : FROM python:3.12-slim\n"
                "DOCKER_PASSWORD=dckr_pat_leaked_secret_in_build\n"
                "ERROR: failed to solve: process \"/bin/sh -c pip install -r requirements.txt\" did not complete successfully: exit code: 1\n"
            )
            raise RuntimeError(f"Container build '{build_id}' failed at step 3/4.")
        digest = "sha256:" + hashlib.sha256(f"{image_tag}:{dockerfile_path}:{seq}".encode()).hexdigest()
        img = ContainerImageReference(
            runtime_kind=self.runtime_kind,
            image_tag=image_tag,
            digest=digest,
            size_bytes=48_234_496,
            user="appuser",
            entrypoint=["python", "-m", "uvicorn", "foundation.app:app"],
            exposed_ports=["8000/tcp"],
            layers_count=5,
        )
        self.images[image_tag] = img
        self.sboms[image_tag] = {
            "spdxVersion": "SPDX-2.3",
            "image_tag": image_tag,
            "digest": digest,
            "packages": [{"name": "fastapi", "version": "0.115.0"}, {"name": "uvicorn", "version": "0.32.0"}],
        }
        self.build_logs[build_id] = (
            f"#1 [internal] load build definition from {dockerfile_path}\n"
            f"DOCKER_PASSWORD=dckr_pat_secret_should_redact\n"
            f"#5 exporting to image {image_tag} {digest}\n"
        )
        self.build_count += 1
        if self.drop_next_response:
            self.drop_next_response = False
            raise RuntimeError("RECONCILIATION_REQUIRED: Container daemon connection lost after build completed.")
        return {"build_id": build_id, "image": img.model_dump(), "log": self.build_logs[build_id]}

    def inspect_image(self, image_tag: str) -> ContainerImageReference:
        if image_tag not in self.images:
            raise KeyError(f"Image '{image_tag}' not found.")
        return self.images[image_tag]

    def push_image(self, *, source_image_tag: str, target_registry_ref: str) -> dict[str, Any]:
        if self.revoked:
            raise PermissionError("Container runtime connection is revoked.")
        img = self.inspect_image(source_image_tag)
        self.registry_manifests[target_registry_ref] = img.digest
        self.push_count += 1
        return {"pushed_digest": img.digest, "target_registry_ref": target_registry_ref}


def prepare_container_build_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    runtime_kind: Literal["docker", "podman"] = "docker",
    context_path: str = ".",
    dockerfile_path: str = "Dockerfile",
    image_tag: str,
    build_args: dict[str, str] | None = None,
) -> ContainerBuildProposal:
    clean_ctx = validate_safe_build_context_path(context_path)
    clean_df = validate_safe_build_context_path(dockerfile_path)
    clean_args = {str(k): str(v) for k, v in (build_args or {}).items()}
    digest = _stable_digest(
        {
            "runtime_kind": runtime_kind,
            "context_path": clean_ctx,
            "dockerfile_path": clean_df,
            "image_tag": image_tag,
            "build_args": clean_args,
        }
    )
    return ContainerBuildProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        runtime_kind=runtime_kind,
        context_path=clean_ctx,
        dockerfile_path=clean_df,
        image_tag=image_tag,
        build_args=clean_args,
        digest=digest,
        summary=f"Build {runtime_kind} image '{image_tag}' from {clean_df}",
    )


def prepare_container_push_proposal(
    *,
    proposal_id: str,
    workspace_id: str,
    project_id: str,
    runtime_kind: Literal["docker", "podman"] = "docker",
    source_image_tag: str,
    source_digest: str,
    target_registry_ref: str,
    allow_insecure_test_transport: bool = False,
) -> ContainerPushProposal:
    clean_target = validate_registry_target(
        target_registry_ref, allow_insecure_test_transport=allow_insecure_test_transport
    )
    digest = _stable_digest(
        {
            "runtime_kind": runtime_kind,
            "source_image_tag": source_image_tag,
            "source_digest": source_digest,
            "target_registry_ref": clean_target,
        }
    )
    return ContainerPushProposal(
        proposal_id=proposal_id,
        workspace_id=workspace_id,
        project_id=project_id,
        runtime_kind=runtime_kind,
        source_image_tag=source_image_tag,
        source_digest=source_digest,
        target_registry_ref=clean_target,
        digest=digest,
        summary=f"Push {source_image_tag} ({source_digest[:18]}) to {clean_target}",
    )


def issue_container_approval(
    *,
    proposal_id: str,
    proposal_digest: str,
    approved_by: str,
    approver_role: str,
    kill_switch_state: str = "normal",
    max_autonomy: str = "assisted",
    read_only: bool = False,
) -> ContainerApprovalEnvelope:
    if read_only or max_autonomy == "read_only":
        raise PermissionError("Container approval blocked in read_only autonomy mode.")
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
        raise PermissionError(f"Role '{approver_role}' cannot approve container builds or pushes.")
    return ContainerApprovalEnvelope(
        proposal_id=proposal_id,
        proposal_digest=proposal_digest,
        approved_by=approved_by,
        approver_role=approver_role,
        decision_id=f"cnt_dec_{uuid.uuid4().hex[:12]}",
        approved_at=_utcnow(),
    )


def triage_container_build_failure(*, build_id: str, redacted_log: str) -> ContainerTriageResult:
    low = redacted_log.lower()
    if "pip install" in low or "requirements.txt" in low or "npm ci" in low:
        cat = "DEPENDENCY_INSTALL_FAILURE"
        fix = "Verify pinned package versions and base OS build dependencies before rebuilding."
    elif "unauthorized" in low or "401" in low or "403" in low or "denied" in low:
        cat = "REGISTRY_AUTH_FAILURE"
        fix = "Verify scoped registry credentials in Self-Service Connections."
    else:
        cat = "DOCKERFILE_STEP_ERROR"
        fix = "Inspect the failing RUN/COPY instruction in the redacted build log."
    excerpt = "\n".join(redacted_log.strip().splitlines()[-4:])[:500]
    return ContainerTriageResult(
        build_id=build_id,
        failure_category=cat,
        root_cause_summary=f"Container build '{build_id}' failed with {cat}.",
        recommended_fix=fix,
        evidence_excerpt=excerpt,
    )


class ContainerExecutionEngine:
    """Governed Docker/Podman build, verification, and registry push engine."""

    def __init__(self, adapter: LiveContainerCliAdapter | StatefulContainerHarness):
        self.adapter = adapter
        self.build_receipts: dict[str, ContainerBuildVerification] = {}
        self.push_receipts: dict[str, ContainerPushVerification] = {}

    def inspect_runtime(self) -> ContainerRuntimeInfo:
        return self.adapter.inspect_runtime()

    def build_image(
        self,
        *,
        proposal: ContainerBuildProposal,
        approval: ContainerApprovalEnvelope,
        operation_id: str,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> ContainerBuildVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"Container build blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("Container build blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("Container runtime connection or grant is revoked.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the container build proposal digest.")
        if operation_id in self.build_receipts:
            return self.build_receipts[operation_id]

        res = self.adapter.build_image(
            context_path=proposal.context_path,
            dockerfile_path=proposal.dockerfile_path,
            image_tag=proposal.image_tag,
            build_args=proposal.build_args,
        )
        img = self.adapter.inspect_image(proposal.image_tag)
        non_root = img.user.strip().lower() not in {"", "root", "0", "0:0"}
        ver = ContainerBuildVerification(
            operation_id=operation_id,
            runtime_kind=proposal.runtime_kind,
            state="SUCCEEDED",
            verified=True,
            image_tag=img.image_tag,
            digest=img.digest,
            non_root_user=non_root,
            build_id=str(res["build_id"]),
            evidence_summary=f"Built & verified {img.image_tag} ({img.digest[:19]}), user={img.user}, layers={img.layers_count}",
        )
        self.build_receipts[operation_id] = ver
        return ver

    def push_image(
        self,
        *,
        proposal: ContainerPushProposal,
        approval: ContainerApprovalEnvelope,
        operation_id: str,
        brokered_registry_secret: str | None = None,
        kill_switch_state: str = "normal",
        max_autonomy: str = "assisted",
        revoked: bool = False,
    ) -> ContainerPushVerification:
        if kill_switch_state != "normal":
            raise PermissionError(f"Container registry push blocked by workspace control '{kill_switch_state}'.")
        if max_autonomy == "read_only":
            raise PermissionError("Container registry push blocked in read_only autonomy mode.")
        if revoked:
            raise PermissionError("Container registry connection or grant is revoked.")
        if not brokered_registry_secret:
            raise PermissionError("Registry push requires an active brokered registry credential.")
        if approval.proposal_id != proposal.proposal_id or approval.proposal_digest != proposal.digest:
            raise PermissionError("Approval envelope does not match the container push proposal digest.")
        if operation_id in self.push_receipts:
            return self.push_receipts[operation_id]

        img = self.adapter.inspect_image(proposal.source_image_tag)
        if img.digest != proposal.source_digest:
            raise ValueError("Source image digest drifted from approved push proposal digest.")
        res = self.adapter.push_image(
            source_image_tag=proposal.source_image_tag,
            target_registry_ref=proposal.target_registry_ref,
        )
        ver = ContainerPushVerification(
            operation_id=operation_id,
            runtime_kind=proposal.runtime_kind,
            state="SUCCEEDED",
            verified=True,
            target_registry_ref=proposal.target_registry_ref,
            pushed_digest=str(res["pushed_digest"]),
            evidence_summary=f"Pushed {proposal.target_registry_ref} -> {str(res['pushed_digest'])[:19]}",
        )
        self.push_receipts[operation_id] = ver
        return ver

    def read_build_logs(self, build_id: str, *, max_bytes: int = 8192) -> dict[str, Any]:
        logs_map = getattr(self.adapter, "build_logs", {})
        raw = str(logs_map.get(build_id, ""))
        cleaned, redacted_count, truncated = _redact_container_logs(raw, max_bytes=max_bytes)
        return {"build_id": build_id, "excerpt": cleaned, "redacted_count": redacted_count, "truncated": truncated}

    def reconcile_build_operation(self, *, image_tag: str, runtime_kind: Literal["docker", "podman"], operation_id: str) -> ContainerBuildVerification:
        try:
            img = self.adapter.inspect_image(image_tag)
        except KeyError:
            return ContainerBuildVerification(
                operation_id=operation_id,
                runtime_kind=runtime_kind,
                state="RECONCILIATION_REQUIRED",
                verified=False,
                image_tag=image_tag,
                build_id="reconcile_missing",
                evidence_summary=f"Image '{image_tag}' not found during crash reconciliation.",
            )
        ver = ContainerBuildVerification(
            operation_id=operation_id,
            runtime_kind=runtime_kind,
            state="SUCCEEDED",
            verified=True,
            image_tag=img.image_tag,
            digest=img.digest,
            non_root_user=img.user.strip().lower() not in {"", "root", "0", "0:0"},
            build_id="reconcile_verified",
            evidence_summary=f"Reconciled image '{img.image_tag}' ({img.digest[:19]}) from runtime inspection.",
        )
        self.build_receipts[operation_id] = ver
        return ver
