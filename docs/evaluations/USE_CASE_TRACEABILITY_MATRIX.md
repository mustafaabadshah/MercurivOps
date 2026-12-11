# Use Case Traceability Matrix (M30 Phase B)

Classification key: `NOT_IMPLEMENTED` | `SCAFFOLDED` | `SIMULATED` | `IMPLEMENTED` (local/mocked tests) | `VERIFIED_LIVE` (real external target verified).

| ID | Domain | Title | Tier | Autonomy | Local Status | Live Status | Evidence / Blocker |
| --- | --- | --- | --- | --- | --- | --- | --- |
| AGT-01 | AGT | Orchestration | Core | L0-L4 | IMPLEMENTED | NOT RUN | Deterministic plans/delegation in `agents.py`/`plans.py`; `deepagents` pkg not installed |
| AGT-02 | AGT | Tool layer | Core | L0-L4 | IMPLEMENTED | NOT RUN | `foundation/tools.py` + `policy.py` dry-run & risk gates |
| AGT-03 | AGT | Guardrails | Core | P0 | IMPLEMENTED | NOT RUN | Policy, approvals, SSRF & Kill Switch enforced |
| AGT-04 | AGT | Evaluation | Core | P0 | IMPLEMENTED | NOT RUN | `foundation/evals.py` 13-scenario regression suite |
| AGT-05 | AGT | Observability | Core | P0 | IMPLEMENTED | NOT RUN | `UsageEvent`, `AgentRun`, `X-Request-ID` |
| AGT-06 | AGT | Kill switch | Core | P0 | IMPLEMENTED | NOT RUN | `WorkspaceControl` (`normal`, `safe_mode`, `emergency_halt`) |
| CI-01 | CI | Pipeline generation | Core | L2 | IMPLEMENTED | NOT RUN | `ci_generate` + sandbox check; live PR requires write-scoped GitHub App |
| CI-02 | CI | Failed build triage | Core | L3 | IMPLEMENTED | NOT RUN | `phase3_ops.triage_and_fix_ci` |
| CI-03 | CI | Auto-fix pull requests | Core | L3 | IMPLEMENTED | NOT RUN | `ci_autofix` + `/publish-pr` (mocked PR in tests) |
| IAC-01 | IAC | Infrastructure from NL | Core | L1/L2 | IMPLEMENTED | NOT RUN | `cloud.generate_opentofu` HCL; `tofu` binary not installed |
| IAC-02 | IAC | Plan review & risk | Core | L1 | IMPLEMENTED | NOT RUN | `phase3_ops.review_iac_and_drift` (static HCL review) |
| IAC-03 | IAC | Drift detection PR | Core | L3 | SIMULATED | NOT RUN | Static pattern check only; no live cloud state diff |
| K8S-01 | K8S | Manifest & Helm gen | Core | L2 | IMPLEMENTED | NOT RUN | `cloud.generate_k8s_gitops` |
| K8S-02 | K8S | Workload recovery | Core | L2/L3 | SIMULATED | NOT RUN | Static YAML heuristics; no live `kind`/`k3d` cluster |
| K8S-03 | K8S | GitOps sync | Core | L2/L3 | SCAFFOLDED | NOT RUN | Argo CD YAML generated; no live Argo CD controller |
| OBS-01 | OBS | Instrumentation | Core | L2 | SCAFFOLDED | NOT RUN | `lab/monitoring/prometheus.yml` created; Prometheus not running |
| OBS-02 | OBS | Log anomaly summary | Core | L0 | IMPLEMENTED | NOT RUN | `phase4_operate.analyze_logs` |
| INC-01 | INC | Alert triage | Core | L3 | IMPLEMENTED | NOT RUN | `IncidentRecord` + `propose_remediation` |
| INC-02 | INC | Root cause analysis | Core | L1 | IMPLEMENTED | NOT RUN | `phase4_operate.analyze_logs` |
| INC-03 | INC | Approved runbooks | Core | L2 | IMPLEMENTED | NOT RUN | `/incidents/{id}/runbook` (3-attempt cap, local state) |
| INC-04 | INC | Automated rollback | Core | L3/L2 | IMPLEMENTED | NOT RUN | `/deployments/{id}/rollback` (local DB state) |
| SEC-01 | SEC | Vulnerability triage | Core | L1 | IMPLEMENTED | NOT RUN | `foundation/security_scan.py` |
| SEC-02 | SEC | Security remediation PR | Core | L3 | IMPLEMENTED | NOT RUN | `phase5_secure_opt.remediate_security` |
| SEC-03 | SEC | Secret leak response | Core | L2 | PARTIAL | NOT RUN | Detection/redaction works; external issuer rotation not wired |
| REL-01 | REL | Progressive delivery | Core | L2 | SCAFFOLDED | NOT RUN | No live Argo Rollouts controller |
| REL-02 | REL | Release notes | Core | L1/L3 | IMPLEMENTED | NOT RUN | `phase4_operate.generate_release_notes` |
| QA-01 | QA | Pull request review | Core | L3 | SCAFFOLDED | NOT RUN | No live PR review comment webhook loop |
| QA-02 | QA | Smoke checks | Core | L0/L4 | IMPLEMENTED | NOT RUN | `phase4_operate.run_smoke_check` |
| DB-01 | DB | Backup restore verify | Core | L2/L3 | IMPLEMENTED | NOT RUN | SQLite snapshot/integrity verified; PostgreSQL `pg_dump` not run |
| FIN-01 | FIN | Cost anomaly detect | Core | L0 | SIMULATED | NOT RUN | Local token/replica heuristics; no cloud billing API |
| FIN-02 | FIN | Idle resource cleanup | Core | L2 | SIMULATED | NOT RUN | Staging record scan only; no live cloud teardown |
| DX-01 | DX | ChatOps interface | Core | Inherits | VERIFIED_LIVE | VERIFIED_LIVE | Verified live in browser (`10/10` tabs) + Groq + GitHub App read |
| GOV-01 | GOV | Tamper-evident audit | Core | P0 | IMPLEMENTED | NOT RUN | SHA-256 hash chain (`AuditEvent` + `/audit/verify`) |
| DOC-01 | DOC | Living runbooks | Core | L3 | IMPLEMENTED | NOT RUN | `phase5_secure_opt.generate_living_runbook` |

**Honest Gate Summary**:
- `VERIFIED_LIVE`: **1** (`DX-01` — local UI/API + GitHub App OAuth/indexing + Groq streaming)
- `IMPLEMENTED` (local/mocked tests): **24**
- `SIMULATED` / `SCAFFOLDED` / `PARTIAL`: **9**
- **Internship Pass (`18/75` VERIFIED_LIVE)**, **Merit (`34/75`)**, and **Distinction (`44/75`)** gates are **NOT YET MET** for live lab execution (`M30_PARTIAL_EXTERNAL_VALIDATION_REQUIRED`).
