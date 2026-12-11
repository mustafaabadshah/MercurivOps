import re


def triage_and_fix_ci(documents, failure_log: str = ""):
    """CI-02 / CI-03: Diagnose workflow or build failures and prepare a sandbox-validated fix."""
    docs = list(documents)
    workflows = [d for d in docs if d.path.startswith(".github/workflows/") and d.path.endswith((".yml", ".yaml"))]
    findings = []
    proposed_files = {}

    for wf in workflows:
        text = wf.text
        updated = text
        if "pull_request_target" in text:
            findings.append(f"{wf.path}: replaced unsafe pull_request_target trigger with pull_request.")
            updated = updated.replace("pull_request_target", "pull_request")
        if "permissions:" not in updated:
            findings.append(f"{wf.path}: added least-privilege permissions (contents: read).")
            updated = updated.replace("jobs:", "permissions:\n  contents: read\n\njobs:", 1)
        if updated != text:
            proposed_files[wf.path] = updated

    low_log = failure_log.lower()
    if "modulenotfounderror" in low_log or "missing dependency" in low_log:
        findings.append("Failure log indicates a missing Python dependency; verify requirements.txt.")
    elif "ruff" in low_log or "lint" in low_log:
        findings.append("Failure log indicates a lint error; run ruff check in sandbox before opening PR.")
    elif not findings and not workflows:
        findings.append("No .github/workflows/*.yml files found; use ci_generate to bootstrap CI.")

    return {
        "use_case": "CI-02/CI-03",
        "diagnosed_workflows": [w.path for w in workflows],
        "findings": findings or ["No automatic workflow defects detected."],
        "proposed_files": proposed_files,
    }


def review_iac_and_drift(documents, declared_env: str = "staging"):
    """IAC-02 / IAC-03: Score OpenTofu/Terraform plan risks and detect configuration drift."""
    docs = list(documents)
    tf_docs = [d for d in docs if d.path.endswith(".tf")]
    risks = []
    proposed_files = {}

    for tf in tf_docs:
        text = tf.text
        if "0.0.0.0/0" in text:
            risks.append({"severity": "HIGH", "path": tf.path, "issue": "Open CIDR 0.0.0.0/0 detected."})
        if '"*"' in text or "'*'" in text:
            risks.append({"severity": "HIGH", "path": tf.path, "issue": "Wildcard IAM/resource permission '*' detected."})
        if "required_providers" not in text:
            risks.append({"severity": "MEDIUM", "path": tf.path, "issue": "Missing pinned required_providers block."})
        if f"-{declared_env}" not in text and "environment" in text.lower():
            risks.append({"severity": "MEDIUM", "path": tf.path, "issue": f"Possible environment drift from '{declared_env}'."})

    score = "HIGH" if any(r["severity"] == "HIGH" for r in risks) else "MEDIUM" if risks else "LOW"
    return {
        "use_case": "IAC-02/IAC-03",
        "tf_files": [d.path for d in tf_docs],
        "risk_score": score,
        "risks": risks,
        "proposed_files": proposed_files,
    }


def troubleshoot_k8s_gitops(documents, symptom: str = ""):
    """K8S-02 / K8S-03: Diagnose Kubernetes workload faults and prepare GitOps PR fixes."""
    docs = list(documents)
    k8s_docs = [
        d for d in docs
        if d.path.endswith((".yml", ".yaml")) and not d.path.startswith(".github/") and "kind:" in d.text
    ]
    findings = []
    proposed_files = {}
    low_symptom = symptom.lower()

    for doc in k8s_docs:
        text = doc.text
        updated = text
        if ":broken" in updated or ":latest" in updated or "imagepullbackoff" in low_symptom:
            updated = re.sub(r":(broken|latest)\b", ":v1.0.0", updated)
            if updated != text:
                findings.append(f"{doc.path}: pinned container image tag to :v1.0.0 to resolve ImagePullBackOff.")
        if "oomkilled" in low_symptom or "memory: 64mi" in updated.lower() or "memory: 128mi" in updated.lower():
            new_text = re.sub(r"memory:\s*(64|128)Mi", "memory: 512Mi", updated, flags=re.IGNORECASE)
            if new_text != updated:
                updated = new_text
                findings.append(f"{doc.path}: increased container memory to 512Mi to mitigate OOMKilled.")
        if "livenessProbe" not in updated and "kind: Deployment" in updated:
            findings.append(f"{doc.path}: missing livenessProbe on Deployment.")
        if updated != text:
            proposed_files[doc.path] = updated

    return {
        "use_case": "K8S-02/K8S-03",
        "manifests": [d.path for d in k8s_docs],
        "findings": findings or ["No Kubernetes manifest defects detected."],
        "proposed_files": proposed_files,
    }
