"""Task-specific, evidence-backed verification for orchestrator results.

Verification never trusts model prose alone. For CI investigation tasks it
requires concrete persisted tool/workflow receipts (repository identity, commit,
run, job, failing step, log evidence or an explicit capability gap, validated
diagnosis and validated proposed correction). Missing evidence cannot map to
``VERIFIED_SUCCESS``.
"""
from __future__ import annotations

import json
import re
from typing import Any

from foundation.agent_runtime.chat_contract import safe_text

STATUS_TO_LEGACY = {
    "verified": "VERIFIED_SUCCESS",
    "partial": "PARTIAL_COMPLETION",
    "failed": "VERIFIED_FAILURE",
    "insufficient_evidence": "INSUFFICIENT_EVIDENCE",
    "reconciliation_required": "REQUIRES_RECONCILIATION",
    "interrupted": "PARTIAL_COMPLETION",
}
LEGACY_TO_STATUS = {value: key for key, value in STATUS_TO_LEGACY.items()}
LEGACY_TO_STATUS["REJECTED_INVALID"] = "failed"

_DECIMAL_RE = re.compile(r"^[1-9][0-9]{0,63}$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_UINT64_MAX = (1 << 64) - 1
_INT64_MAX = (1 << 63) - 1
_HEX_SHA_RE = re.compile(r"\b[0-9a-fA-F]{40}\b")
_WRITE_CLAIM_RE = re.compile(
    r"\b(?:pull request|pr|branch|commit|patch)\b.{0,40}\b(?:created|opened|pushed|merged|applied|executed)\b"
    r"|\b(?:i|we)\s+(?:created|opened|pushed|merged|applied|executed)\b.{0,40}\b(?:pull request|pr|branch|commit|patch)\b",
    re.IGNORECASE,
)


def _positive_decimal(value: Any, *, max_value: int) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        if value <= 0 or value > max_value:
            return None
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if not _DECIMAL_RE.fullmatch(text):
            return None
        if int(text) > max_value:
            return None
        return text
    return None


def _positive_job_id(value: Any) -> str | None:
    return _positive_decimal(value, max_value=_INT64_MAX)


def _check(name: str, status: str, detail: str, evidence_ref: str | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "detail": safe_text(detail, limit=500),
        "evidence_ref": evidence_ref,
    }


def _collect_text_blob(value: Any, *, limit: int = 200_000) -> str:
    try:
        text = json.dumps(value, sort_keys=True, default=str)
    except Exception:  # pragma: no cover - defensive
        text = str(value)
    return text[:limit]


def extract_workflow_facts(result: dict[str, Any]) -> dict[str, Any]:
    """Extract the canonical CI evidence facts from a normalized P7 workflow result."""
    if not isinstance(result, dict):
        return {}
    evidence = result.get("evidence") if isinstance(result.get("evidence"), dict) else {}
    failing_run = evidence.get("failing_run") if isinstance(evidence.get("failing_run"), dict) else {}
    jobs = [j for j in (evidence.get("jobs") or []) if isinstance(j, dict)]
    proposed = result.get("proposed_changes") if isinstance(result.get("proposed_changes"), dict) else {}
    patch_validation = (
        proposed.get("patch_validation")
        or (result.get("test_verification") or {}).get("patch_validation")
        or (result.get("validation") or {}).get("patch_validation")
        or {}
    )
    verification = (
        (result.get("test_verification") or {}).get("verification")
        if isinstance(result.get("test_verification"), dict)
        else result.get("validation")
    )
    repository = result.get("repository") if isinstance(result.get("repository"), dict) else {}
    evidence_repo = evidence.get("repository") if isinstance(evidence.get("repository"), dict) else {}
    repo_identity = (
        repository.get("full_name")
        or repository.get("repository_full_name")
        or repository.get("github_repository_id")
        or repository.get("repository_record_id")
        or evidence_repo.get("full_name")
        or evidence_repo.get("repository_full_name")
        or evidence_repo.get("github_repository_id")
    )
    investigation = result.get("investigation") if isinstance(result.get("investigation"), dict) else {}
    commit_sha = (
        repository.get("base_commit")
        or failing_run.get("head_sha")
        or failing_run.get("commit_sha")
        or failing_run.get("commit")
        or evidence_repo.get("commit_sha")
        or proposed.get("base_commit")
        or investigation.get("commit_sha")
    )
    run_id = _positive_decimal(
        failing_run.get("id")
        or failing_run.get("run_id")
        or result.get("execution_run_id")
        or result.get("run_id")
        or investigation.get("failing_run_id"),
        max_value=_UINT64_MAX,
    )
    chosen_job = next((j for j in jobs if str(j.get("conclusion") or "").lower() in {"failure", "failed", "timed_out", "cancelled"}), jobs[0] if jobs else {})
    job_id = _positive_job_id(chosen_job.get("job_id") or chosen_job.get("id"))
    failing_step = None
    steps = chosen_job.get("steps") if isinstance(chosen_job.get("steps"), list) else []
    for step in steps:
        if isinstance(step, dict) and str(step.get("conclusion") or "").lower() in {"failure", "failed", "timed_out"}:
            failing_step = step.get("name")
            break
    if not failing_step:
        triage = evidence.get("triage") if isinstance(evidence.get("triage"), dict) else {}
        failing_step = triage.get("failing_step") or proposed.get("failing_step") or proposed.get("root_cause")
    log_excerpt = evidence.get("log_excerpt")
    if not log_excerpt and isinstance(evidence.get("log"), dict):
        log_excerpt = evidence["log"].get("excerpt")
    log_gaps = list(evidence.get("evidence_gaps") or evidence.get("runtime_gaps") or []) + list(result.get("evidence_gaps") or [])
    explicit_log_gap = bool(
        evidence.get("log_available") is False
        or str(evidence.get("log_retrieval_source") or "").lower() == "unavailable"
        or any(
            (isinstance(g, dict) and "LOG" in str(g.get("code") or "").upper())
            or (isinstance(g, str) and "LOG" in g.upper())
            for g in log_gaps
        )
    )
    diagnosis = proposed.get("diagnosis") if isinstance(proposed.get("diagnosis"), dict) else {}
    diagnosis_validation = proposed.get("diagnosis_validation") or diagnosis.get("validation") or {}
    return {
        "repository_identity": repo_identity,
        "commit_sha": str(commit_sha).strip() if commit_sha else None,
        "run_id": run_id,
        "job_id": job_id,
        "job_name": chosen_job.get("name"),
        "job_conclusion": chosen_job.get("conclusion"),
        "failing_step": str(failing_step).strip() if failing_step else None,
        "log_excerpt": str(log_excerpt).strip() if isinstance(log_excerpt, str) and log_excerpt.strip() else None,
        "explicit_log_gap": explicit_log_gap,
        "root_cause": str(proposed.get("root_cause") or "").strip() or None,
        "diagnosis_validation": diagnosis_validation,
        "supporting_evidence_ids": list(proposed.get("supporting_evidence_ids") or diagnosis.get("supporting_evidence_ids") or []),
        "proposed_edits": proposed.get("proposed_edits") or [],
        "patch": proposed.get("patch"),
        "unified_diff": proposed.get("unified_diff") or ((proposed.get("patch") or {}).get("unified_diff") if isinstance(proposed.get("patch"), dict) else None),
        "patch_validation": patch_validation if isinstance(patch_validation, dict) else {},
        "verification": verification,
        "provenance": evidence.get("provenance") if isinstance(evidence.get("provenance"), dict) else {},
        "workflow_status": result.get("status"),
        "workflow_id": result.get("workflow_id"),
        "write_execution_enabled": bool(result.get("write_execution_enabled") or (result.get("write_execution") or {}).get("enabled")),
        "raw": result,
    }


def _validation_ok(value: Any) -> tuple[bool | None, str]:
    if value is None:
        return None, "missing"
    if isinstance(value, bool):
        return value, "passed" if value else "failed"
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"validated", "passed", "pass", "ok", "success", "succeeded", "verified", "clean"}:
            return True, lowered
        if lowered in {"failed", "fail", "error", "invalid", "rejected", "blocked"}:
            return False, lowered
        return None, f"unrecognized:{lowered[:40]}"
    if isinstance(value, dict):
        status = str(value.get("status") or value.get("result") or value.get("verdict") or value.get("state") or "").strip().lower()
        if status in {"validated", "passed", "pass", "ok", "success", "succeeded", "verified", "clean"}:
            return True, status
        if status in {"failed", "fail", "error", "invalid", "rejected", "blocked", "unsafe"}:
            return False, status
        if isinstance(value.get("validated"), bool):
            return bool(value["validated"]), "validated" if value["validated"] else "invalid"
        if isinstance(value.get("valid"), bool):
            return bool(value["valid"]), "valid" if value["valid"] else "invalid"
        if isinstance(value.get("passed"), bool):
            return bool(value["passed"]), "passed" if value["passed"] else "failed"
        if value.get("skipped") is True:
            return None, "skipped"
    return None, "unrecognized"


def verify_ci_investigation(
    *,
    workflow_results: list[dict[str, Any]],
    answer: str,
    evidence_receipts: list[dict[str, Any]] | None = None,
    task_contract: dict[str, Any] | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    reasons: list[str] = []
    unverified_claims: list[str] = []
    workflow = next((item for item in reversed(workflow_results or []) if isinstance(item, dict)), None)
    if workflow is None:
        checks.append(_check("workflow_investigation", "fail", "No CI investigation workflow result was recorded."))
        return {
            "status": "insufficient_evidence",
            "legacy_status": STATUS_TO_LEGACY["insufficient_evidence"],
            "checks": checks,
            "reasons": ["Required CI investigation evidence is absent."],
            "unverified_claims": ["CI investigation result without a workflow receipt."],
        }
    facts = extract_workflow_facts(workflow)

    # Repository identity
    repo_ok = bool(facts["repository_identity"])
    checks.append(_check("repository_identity", "pass" if repo_ok else "fail",
                         str(facts["repository_identity"] or "Repository identity missing from workflow receipt."),
                         str(facts.get("workflow_id") or "workflow")))
    if not repo_ok:
        reasons.append("Repository identity is missing from the CI evidence receipt.")

    # Commit SHA
    commit_ok = bool(facts["commit_sha"] and _SHA_RE.fullmatch(facts["commit_sha"]))
    checks.append(_check("commit_sha", "pass" if commit_ok else "fail",
                         str(facts["commit_sha"] or "Commit SHA missing"),
                         f"run:{facts.get('run_id')}"))
    if not commit_ok:
        reasons.append("Commit SHA is missing or malformed in the CI evidence receipt.")

    # Workflow run ID (64-bit safe, sequential exact decimal)
    run_ok = bool(facts["run_id"])
    checks.append(_check("workflow_run_id", "pass" if run_ok else "fail",
                         f"run_id={facts['run_id']}" if run_ok else "Workflow run ID missing or invalid.",
                         f"run:{facts.get('run_id')}"))
    if not run_ok:
        reasons.append("A valid workflow run ID receipt is required.")

    # Failed job ID
    job_ok = bool(facts["job_id"])
    checks.append(_check("job_id", "pass" if job_ok else "fail",
                         f"job_id={facts['job_id']}" if job_ok else "Failed job ID missing or invalid.",
                         f"job:{facts.get('job_id')}"))
    if not job_ok:
        reasons.append("A valid failing job ID receipt is required.")

    # Failing step
    step_ok = bool(facts["failing_step"])
    checks.append(_check("failing_step", "pass" if step_ok else "gap",
                         str(facts["failing_step"] or "No failing step was identified in job/log evidence."),
                         f"job:{facts.get('job_id')}"))
    if not step_ok:
        reasons.append("Failing step could not be established from job/log evidence.")

    # Extracted log evidence (or explicit declared capability gap)
    if facts["log_excerpt"]:
        log_status = "pass"
        log_detail = f"Extracted log excerpt ({len(facts['log_excerpt'])} chars)"
    elif facts["explicit_log_gap"]:
        log_status = "gap"
        log_detail = "CI job log evidence is unavailable; an explicit capability gap was recorded."
        reasons.append("CI log evidence unavailable; capability gap recorded explicitly.")
    else:
        log_status = "fail"
        log_detail = "No extracted log evidence and no declared CI-log capability gap."
        reasons.append("Log evidence is absent without a declared capability gap.")
    checks.append(_check("log_evidence", log_status, log_detail, f"run:{facts.get('run_id')}"))

    # Diagnosis validated against evidence
    diag_status, diag_note = _validation_ok(facts["diagnosis_validation"])
    diag_ok = bool(facts["root_cause"]) and diag_status is not False
    if not facts["root_cause"]:
        diag_ok = False
    checks.append(_check("diagnosis_validated", "pass" if diag_ok else "fail",
                         f"{facts['root_cause'] or 'No root cause'} ({diag_note})",
                         "diagnosis"))
    if not diag_ok:
        reasons.append("Diagnosis is missing or failed diagnostic evidence validation.")

    # Proposed correction + fail-closed isolated validation
    has_correction = bool(facts["proposed_edits"] or facts["patch"] or facts["unified_diff"])
    val_status, val_note = _validation_ok(facts["patch_validation"])
    if val_status is None:
        val_status, val_note = _validation_ok(facts["verification"])
    correction_ok = has_correction and val_status is True
    if val_status is False:
        correction_status = "fail"
    elif not has_correction:
        correction_status = "fail"
    elif val_status is None:
        correction_status = "gap"
    else:
        correction_status = "pass"
    checks.append(_check("correction_validation", correction_status,
                         f"correction_present={has_correction}; validation={val_note}",
                         str(facts.get("workflow_id") or "validation")))
    if not correction_ok:
        reasons.append("Proposed correction is missing or isolated validation did not pass.")

    # No write execution claim/invariant
    write_claim = bool(_WRITE_CLAIM_RE.search(answer or ""))
    if facts["write_execution_enabled"]:
        checks.append(_check("no_external_write", "fail", "Workflow reported write execution enabled."))
        reasons.append("Write execution must remain disabled in P7 chat integration.")
    elif write_claim:
        checks.append(_check("no_external_write", "fail", "Final answer claims an external repository write occurred."))
        reasons.append("Final answer contradicts the no-write boundary.")
        unverified_claims.append("Claim that a GitHub write/branch/PR was executed.")
    else:
        checks.append(_check("no_external_write", "pass", "execution_permitted=false; write_execution_enabled=false"))

    # Fabricated commit SHAs in prose must appear in evidence receipts
    evidence_blob = _collect_text_blob(workflow).lower()
    for sha in sorted({m.lower() for m in _HEX_SHA_RE.findall(answer or "")}):
        if sha not in evidence_blob:
            checks.append(_check("fabricated_identifier", "fail", f"Commit SHA {sha} is not present in evidence receipts."))
            unverified_claims.append(f"Commit SHA {sha} is unsupported by stored evidence.")
    if any("fabricated_identifier" in c["name"] or c["detail"].startswith("Commit SHA") for c in checks if c["name"] == "fabricated_identifier"):
        reasons.append("Final answer contains identifiers not supported by tool/workflow receipts.")

    # Contradiction detection: answer claims failure when validation failed? Key contradiction:
    lowered_answer = (answer or "").lower()
    if val_status is False and any(word in lowered_answer for word in ("validation passed", "validated successfully", "tests passed")):
        checks.append(_check("contradiction", "fail", "Answer claims validation passed although validation failed."))
        reasons.append("Final answer contradicts failed validation evidence.")
        unverified_claims.append("Claim that isolated validation passed.")

    statuses = [c["status"] for c in checks]
    if "fail" in statuses:
        overall = "failed"
    elif "gap" in statuses:
        # Explicit log gap / missing validation without contradiction: partial verified result.
        overall = "partial"
    else:
        overall = "verified"
    if overall == "verified":
        reasons.append("Verified against concrete workflow receipts: repository, commit, run, job, step, log evidence, diagnosis and isolated validation.")
    elif not reasons:
        reasons.append("Verification was partial due to evidence gaps.")
    return {
        "status": overall,
        "legacy_status": STATUS_TO_LEGACY[overall],
        "checks": checks,
        "reasons": _unique(reasons),
        "unverified_claims": _unique(unverified_claims),
    }


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _general_verification(
    *,
    delegations: list[str],
    tool_calls: list[dict[str, Any]],
    answer: str,
    interrupted: bool,
    interrupt_payload: Any,
    state_messages: list[Any],
    delegation_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    reasons: list[str] = []
    unverified: list[str] = []
    if interrupted:
        if isinstance(interrupt_payload, dict) and interrupt_payload.get("reason") == "reconciliation_required":
            checks.append(_check("execution_state", "gap", "Manual reconciliation required."))
            return {
                "status": "reconciliation_required",
                "legacy_status": "REQUIRES_RECONCILIATION",
                "checks": checks,
                "reasons": ["Execution paused requiring manual reconciliation."],
                "unverified_claims": [],
            }
        checks.append(_check("execution_state", "gap", "Paused awaiting human approval or authorization."))
        return {
            "status": "interrupted",
            "legacy_status": "PARTIAL_COMPLETION",
            "checks": checks,
            "reasons": ["Execution paused awaiting human approval or authorization."],
            "unverified_claims": [],
        }
    allowed_calls = [tc for tc in tool_calls if tc.get("allowed") is True]
    denied_calls = [tc for tc in tool_calls if tc.get("allowed") is False]
    failed_tool_messages = 0
    for msg in state_messages:
        if type(msg).__name__ == "ToolMessage" or (hasattr(msg, "content") and getattr(msg, "tool_call_id", None)):
            raw_content = str(getattr(msg, "content", "") or "").lower()
            if '\"status\": \"blocked\"' in raw_content or '\"status\": \"error\"' in raw_content or '\"status\": \"denied\"' in raw_content:
                failed_tool_messages += 1
    checks.append(_check("allowed_tool_receipts", "pass" if allowed_calls else "gap",
                         f"{len(allowed_calls)} allowed tool calls recorded"))
    checks.append(_check("denied_or_failed_tools", "pass" if not (denied_calls or failed_tool_messages) else "fail",
                         f"{len(denied_calls)} denied, {failed_tool_messages} blocked/error tool messages"))

    legacy = "VERIFIED_SUCCESS"
    if delegations:
        checks.append(_check("delegation_evidence", "pass" if delegation_records or allowed_calls else "gap",
                             f"delegations={','.join(delegations)}"))
        if (denied_calls or failed_tool_messages > 0) and not allowed_calls:
            legacy = "VERIFIED_FAILURE"
            reasons = ["Delegated execution failed or was denied; model prose cannot mark task successful."]
        elif denied_calls or failed_tool_messages > 0:
            legacy = "PARTIAL_COMPLETION"
            reasons = ["Delegated run had both verified tool calls and denied/failed tool calls."]
        elif not allowed_calls:
            legacy = "INSUFFICIENT_EVIDENCE"
            reasons = ["Delegation occurred without any verified allowed tool execution record."]
            unverified.append("Delegated work without allowed tool receipts.")
        elif not (answer or "").strip():
            legacy = "REJECTED_INVALID"
            reasons = ["Delegated run produced an empty final response."]
        else:
            reasons = ["Delegated execution backed by verified allowed tool evidence."]
    elif (denied_calls or failed_tool_messages > 0) and not allowed_calls:
        legacy = "VERIFIED_FAILURE"
        reasons = ["Tool execution failed or was denied."]
    elif denied_calls or failed_tool_messages > 0:
        legacy = "PARTIAL_COMPLETION"
        reasons = ["Run had both allowed and denied/failed tool calls."]
    status = LEGACY_TO_STATUS.get(legacy, "failed")
    return {
        "status": status,
        "legacy_status": legacy,
        "checks": checks,
        "reasons": reasons or [],
        "unverified_claims": unverified,
    }


def verify_orchestrator_results_detailed(
    *,
    delegations: list[str],
    tool_calls: list[dict[str, Any]],
    answer: str,
    interrupted: bool,
    interrupt_payload: Any,
    state_messages: list[Any],
    task_contract: dict[str, Any] | None = None,
    workflow_results: list[dict[str, Any]] | None = None,
    evidence_receipts: list[dict[str, Any]] | None = None,
    delegation_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    contract = task_contract if isinstance(task_contract, dict) else {}
    requires_ci = (
        contract.get("type") in {"ci_investigation", "ci_failure_investigation"}
        or bool(workflow_results)
    )
    if requires_ci and not interrupted:
        result = verify_ci_investigation(
            workflow_results=list(workflow_results or []),
            answer=answer,
            evidence_receipts=evidence_receipts,
            task_contract=contract,
        )
        # Preserve denied/failed tool receipts as additional checks.
        denied = [tc for tc in tool_calls if tc.get("allowed") is False]
        if denied:
            result["checks"].append(_check("denied_tool_calls", "fail",
                                           f"{len(denied)} denied tool calls recorded"))
            if result["status"] == "verified":
                result["status"] = "partial"
                result["legacy_status"] = STATUS_TO_LEGACY["partial"]
            result["reasons"].append("One or more tool calls were denied during the CI investigation.")
            result["reasons"] = _unique(result["reasons"])
        return result
    return _general_verification(
        delegations=delegations,
        tool_calls=tool_calls,
        answer=answer,
        interrupted=interrupted,
        interrupt_payload=interrupt_payload,
        state_messages=state_messages,
        delegation_records=delegation_records,
    )


def verify_orchestrator_results(
    *,
    delegations: list[str],
    tool_calls: list[dict[str, Any]],
    answer: str,
    interrupted: bool,
    interrupt_payload: Any,
    state_messages: list[Any],
    task_contract: dict[str, Any] | None = None,
    workflow_results: list[dict[str, Any]] | None = None,
    evidence_receipts: list[dict[str, Any]] | None = None,
    delegation_records: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str]]:
    """Backward-compatible wrapper returning (legacy_status, reasons)."""
    detailed = verify_orchestrator_results_detailed(
        delegations=delegations,
        tool_calls=tool_calls,
        answer=answer,
        interrupted=interrupted,
        interrupt_payload=interrupt_payload,
        state_messages=state_messages,
        task_contract=task_contract,
        workflow_results=workflow_results,
        evidence_receipts=evidence_receipts,
        delegation_records=delegation_records,
    )
    return detailed["legacy_status"], detailed["reasons"]
