import re

from foundation.github import CREDENTIAL


def scan_documents(documents):
    """Run deterministic DevSecOps checks over indexed files without exposing raw secret values."""
    findings = []
    for doc in documents:
        path = doc.path
        lines = doc.text.splitlines()
        for lineno, line in enumerate(lines, start=1):
            if CREDENTIAL.search(line):
                findings.append({
                    "severity": "HIGH",
                    "category": "secret_pattern",
                    "path": path,
                    "line": lineno,
                    "message": "Potential credential or secret literal detected (value redacted).",
                })

        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            text = doc.text
            if "pull_request_target" in text:
                findings.append({
                    "severity": "HIGH",
                    "category": "workflow_security",
                    "path": path,
                    "line": 1,
                    "message": "Workflow uses pull_request_target; verify untrusted PR code is never checked out or executed.",
                })
            if "permissions:" not in text:
                findings.append({
                    "severity": "MEDIUM",
                    "category": "workflow_least_privilege",
                    "path": path,
                    "line": 1,
                    "message": "Workflow does not declare explicit top-level permissions.",
                })
            if re.search(r"\$\{\{\s*github\.event\.(?:issue|pull_request|comment)\.", text):
                findings.append({
                    "severity": "HIGH",
                    "category": "workflow_injection",
                    "path": path,
                    "line": 1,
                    "message": "Untrusted github.event context interpolated directly; bind via env variable instead.",
                })

        if path.lower().endswith("dockerfile"):
            if ":latest" in doc.text.lower():
                findings.append({
                    "severity": "LOW",
                    "category": "container_hygiene",
                    "path": path,
                    "line": 1,
                    "message": "Dockerfile references :latest base image tag; pin a specific version or digest.",
                })
            if "user " not in doc.text.lower():
                findings.append({
                    "severity": "MEDIUM",
                    "category": "container_hygiene",
                    "path": path,
                    "line": 1,
                    "message": "Dockerfile has no non-root USER directive.",
                })

    high = sum(1 for f in findings if f["severity"] == "HIGH")
    medium = sum(1 for f in findings if f["severity"] == "MEDIUM")
    low = sum(1 for f in findings if f["severity"] == "LOW")
    return {
        "verdict": "PASS" if not findings else "PARTIAL" if high == 0 else "FAIL",
        "summary": {"total": len(findings), "high": high, "medium": medium, "low": low},
        "findings": findings[:50],
    }
