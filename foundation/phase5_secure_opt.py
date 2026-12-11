import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from foundation.intelligence import detect_stack
from foundation.security_scan import scan_documents


def remediate_security(documents):
    """SEC-02 / SEC-03: Prepare security remediation patches and secret rotation guidance."""
    docs = list(documents)
    scan = scan_documents(docs)
    proposed_files = {}
    actions = []

    for doc in docs:
        if doc.path.startswith(".github/workflows/") and doc.path.endswith((".yml", ".yaml")):
            updated = doc.text.replace("pull_request_target", "pull_request")
            if "permissions:" not in updated and "jobs:" in updated:
                updated = updated.replace("jobs:", "permissions:\n  contents: read\n\njobs:", 1)
            if updated != doc.text:
                proposed_files[doc.path] = updated
                actions.append(f"Hardened workflow permissions/triggers in {doc.path}.")
        elif doc.path.lower().endswith("dockerfile"):
            updated = re.sub(r":latest\b", ":3.12-slim", doc.text)
            if "user " not in updated.lower():
                updated = updated.rstrip() + "\nUSER app\n"
            if updated != doc.text:
                proposed_files[doc.path] = updated
                actions.append(f"Pinned base image and added non-root USER in {doc.path}.")

    secret_findings = [f for f in scan["findings"] if f["category"] == "secret_pattern"]
    if secret_findings:
        actions.append(
            f"Detected {len(secret_findings)} secret pattern(s): revoke/rotate credentials at issuer before merging.",
        )

    return {
        "use_case": "SEC-02/SEC-03",
        "scan_verdict": scan["verdict"],
        "actions": actions or ["No automated security patches required."],
        "proposed_files": proposed_files,
    }


def verify_database_backup(engine):
    """DB-01: Verify database integrity and test a non-destructive backup/restore cycle."""
    if engine.dialect.name != "sqlite":
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        return {
            "use_case": "DB-01",
            "dialect": engine.dialect.name,
            "verdict": "PARTIAL",
            "detail": "Live connection verified; external pg_dump/restore verification required.",
        }

    db_file = engine.url.database
    if not db_file or db_file == ":memory:":
        return {
            "use_case": "DB-01",
            "dialect": "sqlite",
            "verdict": "PARTIAL",
            "detail": "In-memory SQLite database has no on-disk file to snapshot.",
        }

    src = Path(db_file)
    if not src.is_file():
        return {"use_case": "DB-01", "dialect": "sqlite", "verdict": "FAIL", "detail": "Database file missing."}

    with tempfile.TemporaryDirectory(prefix="mvops-backup-") as tmp:
        backup_path = Path(tmp) / "restore-check.sqlite3"
        shutil.copy2(src, backup_path)
        conn = sqlite3.connect(backup_path)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
        finally:
            conn.close()

    return {
        "use_case": "DB-01",
        "dialect": "sqlite",
        "verdict": "PASS" if integrity == "ok" and tables > 0 else "FAIL",
        "integrity": integrity,
        "tables_verified": tables,
        "detail": f"Restored snapshot verified ({tables} tables, integrity={integrity}).",
    }


def analyze_finops(usage_rows, deployments, documents):
    """FIN-01 / FIN-02: Detect usage anomalies and idle/oversized resources."""
    total_units = sum(r.units for r in usage_rows)
    idle_staging = [
        {"id": d.id, "service": d.target_service, "environment": d.environment, "status": d.status}
        for d in deployments
        if d.environment == "staging" and d.status in {"awaiting_approval", "approved"}
    ]
    recommendations = []
    if total_units > 10000:
        recommendations.append("High token/compute usage detected; route routine Q&A to lower-cost models.")
    if idle_staging:
        recommendations.append(
            f"Found {len(idle_staging)} staging deployment(s) eligible for scheduled teardown or scale-to-zero.",
        )
    for doc in documents:
        if doc.path.endswith((".yml", ".yaml")) and "replicas: " in doc.text:
            for m in re.finditer(r"replicas:\s*(\d+)", doc.text):
                if int(m.group(1)) > 3:
                    recommendations.append(f"{doc.path}: high replica count ({m.group(1)}) may exceed lab budget.")
    return {
        "use_case": "FIN-01/FIN-02",
        "total_usage_units": total_units,
        "idle_staging_count": len(idle_staging),
        "idle_resources": idle_staging,
        "recommendations": recommendations or ["No cost anomalies or idle resources detected."],
    }


def generate_living_runbook(repo_name: str, commit: str, documents, incidents):
    """DOC-01: Generate a living operational runbook with limits and kill-switch instructions."""
    stack = detect_stack(documents)
    open_incidents = [i for i in incidents if i.status == "open"]
    lines = [
        f"# Living Runbook — {repo_name}",
        f"- **Indexed Commit**: `{commit[:12]}`",
        f"- **Detected Stack**: {', '.join(stack['languages'] + stack['frameworks']) or 'General'}",
        f"- **Workflows**: {', '.join(stack['workflows']) or 'None'}",
        f"- **Open Incidents**: {len(open_incidents)}",
        "",
        "## Guardrails & Emergency Disable",
        "- **Kill Switch**: Set `PUT /api/v1/workspaces/{id}/control` to `safe_mode` (read-only) or `emergency_halt` (block all).",
        "- **Autonomy Cap**: Production and destructive operations never exceed `L2`.",
        "- **Runbook Retry Cap**: Maximum 3 automated attempts before human escalation.",
    ]
    return {"use_case": "DOC-01", "repository": repo_name, "markdown": "\n".join(lines)}
