DOMAINS = (
    {"code": "AGT", "name": "Agent Platform and LLMOps", "core": 6, "stretch": 2},
    {"code": "CI", "name": "CI/CD Pipeline Automation", "core": 3, "stretch": 3},
    {"code": "IAC", "name": "Infrastructure as Code", "core": 3, "stretch": 3},
    {"code": "K8S", "name": "Containers and Kubernetes", "core": 3, "stretch": 3},
    {"code": "OBS", "name": "Observability and Monitoring", "core": 2, "stretch": 3},
    {"code": "INC", "name": "Incident Response", "core": 4, "stretch": 3},
    {"code": "SEC", "name": "DevSecOps and Supply Chain", "core": 3, "stretch": 4},
    {"code": "REL", "name": "Release Management", "core": 2, "stretch": 3},
    {"code": "QA", "name": "Testing and Quality", "core": 2, "stretch": 2},
    {"code": "DB", "name": "Database Operations", "core": 1, "stretch": 3},
    {"code": "FIN", "name": "FinOps", "core": 2, "stretch": 3},
    {"code": "DX", "name": "Developer Experience", "core": 1, "stretch": 4},
    {"code": "GOV", "name": "Governance and Compliance", "core": 1, "stretch": 3},
    {"code": "DOC", "name": "Documentation and Knowledge", "core": 1, "stretch": 2},
)

CORE_CASES = (
    ("AGT-01", "AGT", "Orchestration", "L0-L4", "Platform", "partial"),
    ("AGT-02", "AGT", "Tool layer (typed, least privilege, dry-run)", "L0-L4", "Platform", "implemented"),
    ("AGT-03", "AGT", "Guardrails (policy, approvals, injection defence)", "P0", "Govern", "implemented"),
    ("AGT-04", "AGT", "Evaluation (replayable scenario suite)", "P0", "Platform", "implemented"),
    ("AGT-05", "AGT", "Observability (traces, tool events, cost, latency)", "P0", "Platform", "partial"),
    ("AGT-06", "AGT", "Kill switch (emergency halt & safe mode)", "P0", "Govern", "implemented"),
    ("CI-01", "CI", "Pipeline generation", "L2", "Generate", "implemented"),
    ("CI-02", "CI", "Failed build triage", "L3", "Diagnose", "implemented"),
    ("CI-03", "CI", "Auto-fix pull requests", "L3", "Remediate", "implemented"),
    ("IAC-01", "IAC", "Infrastructure from natural language", "L1/L2", "Generate", "implemented"),
    ("IAC-02", "IAC", "Plan review and risk scoring", "L1", "Detect", "implemented"),
    ("IAC-03", "IAC", "Drift detection and reconciliation PR", "L3", "Detect", "partial"),
    ("K8S-01", "K8S", "Manifest and Helm generation", "L2", "Generate", "implemented"),
    ("K8S-02", "K8S", "Workload troubleshooting and recovery", "L2/L3", "Remediate", "implemented"),
    ("K8S-03", "K8S", "GitOps synchronization management", "L2/L3", "Operate", "partial"),
    ("OBS-01", "OBS", "Instrumentation bootstrap", "L2", "Generate", "pending"),
    ("OBS-02", "OBS", "Log anomaly summarization", "L0", "Diagnose", "implemented"),
    ("INC-01", "INC", "Alert triage and enrichment", "L3", "Diagnose", "implemented"),
    ("INC-02", "INC", "Root cause analysis", "L1", "Diagnose", "implemented"),
    ("INC-03", "INC", "Approved runbook execution", "L2", "Operate", "implemented"),
    ("INC-04", "INC", "Automated rollback", "L3/L2", "Remediate", "implemented"),
    ("SEC-01", "SEC", "Vulnerability triage", "L1", "Detect", "implemented"),
    ("SEC-02", "SEC", "Security remediation PRs", "L3", "Remediate", "implemented"),
    ("SEC-03", "SEC", "Secret leak response", "L2", "Remediate", "implemented"),
    ("REL-01", "REL", "Progressive delivery", "L2", "Operate", "partial"),
    ("REL-02", "REL", "Release notes", "L1/L3", "Assist", "implemented"),
    ("QA-01", "QA", "Pull request review", "L3", "Assist", "partial"),
    ("QA-02", "QA", "Post-deployment smoke checks", "L0/L4", "Operate", "implemented"),
    ("DB-01", "DB", "Backup restore verification", "L2/L3", "Operate", "implemented"),
    ("FIN-01", "FIN", "Cost anomaly detection", "L0", "Detect", "implemented"),
    ("FIN-02", "FIN", "Idle resource cleanup", "L2", "Optimise", "implemented"),
    ("DX-01", "DX", "ChatOps interface", "Inherits", "Assist", "implemented"),
    ("GOV-01", "GOV", "Tamper-evident audit trail", "P0", "Govern", "implemented"),
    ("DOC-01", "DOC", "Living runbooks", "L3", "Assist", "implemented"),
)

RECOMMENDED_STRETCH = (
    "AGT-07", "AGT-08", "CI-05", "IAC-04", "IAC-05",
    "OBS-05", "INC-05", "SEC-05", "DX-04", "DOC-03",
)


def registry_summary():
    core_total = sum(d["core"] for d in DOMAINS)
    stretch_total = sum(d["stretch"] for d in DOMAINS)
    implemented = sum(1 for c in CORE_CASES if c[5] == "implemented")
    partial = sum(1 for c in CORE_CASES if c[5] == "partial")
    return {
        "domains": list(DOMAINS),
        "counts": {"domains": len(DOMAINS), "core": core_total, "stretch": stretch_total, "total": core_total + stretch_total},
        "gates": {"pass": 18, "merit": 34, "distinction": 44},
        "progress": {"implemented_core": implemented, "partial_core": partial, "total_core": len(CORE_CASES)},
        "core_cases": [
            {"id": cid, "domain": dom, "title": title, "autonomy": auto, "type": typ, "status": status}
            for cid, dom, title, auto, typ, status in CORE_CASES
        ],
        "recommended_stretch": list(RECOMMENDED_STRETCH),
    }
