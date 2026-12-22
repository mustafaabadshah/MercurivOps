"""Safe, read-only local plan-validation runner producing SHA-256 verification receipts.

Invariants:
- Never executes arbitrary shell commands or mutates repository files.
- Never reads `.env` values or secret files.
- Requires an explicit `grant_approved=True` and an existing directory root.
- Produces a deterministic `receipt_digest` for independent audit verification.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

_DOCKERFILE_NAMES = ("Dockerfile", "backend/Dockerfile", "frontend/Dockerfile")
_COMPOSE_NAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
_SUSPECT_ENV_SECRET_RE = re.compile(
    r"(?im)^\s*ENV\s+\S*(?:SECRET|PASSWORD|API_KEY|TOKEN)\s*=\s*(?!\s*$|\s*\[|\s*<)[^\s]+"
)


def _check_dockerfiles(root: Path) -> dict[str, Any]:
    found = [rel for rel in _DOCKERFILE_NAMES if (root / rel).is_file()]
    if not found:
        return {"check": "dockerfile_check", "status": "gap", "detail": "No Dockerfile found in standard paths."}
    warnings: list[str] = []
    for rel in found:
        text = (root / rel).read_text(encoding="utf-8", errors="ignore")
        if "FROM " not in text.upper():
            warnings.append(f"{rel}: missing FROM instruction")
        if _SUSPECT_ENV_SECRET_RE.search(text):
            warnings.append(f"{rel}: literal secret-like ENV assignment detected")
    if warnings:
        return {"check": "dockerfile_check", "status": "warn", "files": found, "detail": "; ".join(warnings)}
    return {"check": "dockerfile_check", "status": "pass", "files": found, "detail": f"Validated {len(found)} Dockerfile(s)."}


def _check_compose(root: Path) -> dict[str, Any]:
    found = [rel for rel in _COMPOSE_NAMES if (root / rel).is_file()]
    if not found:
        return {"check": "compose_check", "status": "gap", "detail": "No docker-compose / compose file found."}
    services: list[str] = []
    for rel in found:
        text = (root / rel).read_text(encoding="utf-8", errors="ignore")
        in_services = False
        for line in text.splitlines():
            if line.strip() == "services:":
                in_services = True
                continue
            if in_services:
                if line and not line.startswith((" ", "\t", "#")):
                    in_services = False
                    continue
                m = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
                if m:
                    services.append(m.group(1))
    return {
        "check": "compose_check",
        "status": "pass",
        "files": found,
        "services": services,
        "detail": f"Found {len(found)} compose file(s) declaring {len(services)} service(s).",
    }


def _check_ci_workflows(root: Path) -> dict[str, Any]:
    wf_dir = root / ".github" / "workflows"
    if not wf_dir.is_dir():
        return {"check": "ci_workflow_check", "status": "gap", "files": [], "detail": "No .github/workflows directory present."}
    files = sorted(p.name for p in wf_dir.iterdir() if p.is_file() and p.suffix.lower() in {".yml", ".yaml"})
    if not files:
        return {"check": "ci_workflow_check", "status": "gap", "files": [], "detail": "No workflow YAML files found."}
    return {"check": "ci_workflow_check", "status": "pass", "files": files, "detail": f"Found {len(files)} CI workflow file(s)."}


def run_safe_local_plan_validation(
    *,
    plan_id: str,
    plan_digest: str,
    canonical_root: str | Path,
    grant_approved: bool,
) -> dict[str, Any]:
    """Run read-only local validation checks for an approved plan and return a hashed receipt."""
    if not grant_approved:
        raise PermissionError("Local plan validation requires an explicit approved LocalDirectoryGrant.")
    if not plan_id.strip() or not plan_digest.strip():
        raise ValueError("plan_id and plan_digest are required.")
    root = Path(canonical_root).resolve()
    if not root.is_dir():
        raise ValueError(f"Approved directory root does not exist: {root}")

    checks = [
        _check_dockerfiles(root),
        _check_compose(root),
        _check_ci_workflows(root),
    ]
    statuses = {c["status"] for c in checks}
    if "warn" in statuses:
        overall = "PARTIAL_COMPLETION"
    elif "pass" in statuses and "gap" in statuses:
        overall = "PARTIAL_COMPLETION"
    elif statuses == {"pass"}:
        overall = "VERIFIED_SUCCESS"
    else:
        overall = "VERIFIED_FAILURE"

    body = {
        "plan_id": plan_id.strip(),
        "plan_digest": plan_digest.strip(),
        "canonical_root": str(root),
        "overall_status": overall,
        "checks": checks,
        "read_only": True,
        "executed_at": int(time.time()),
    }
    digest_input = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    body["receipt_digest"] = hashlib.sha256(digest_input).hexdigest()
    return body
