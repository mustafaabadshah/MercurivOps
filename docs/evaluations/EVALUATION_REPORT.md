# MercurivOps Evaluation Report (M25–M29)

## 1. Regression & Benchmark Coverage
- **Evaluation Suite**: `mercurivops-v2-full-regression` ([evals.py](file:///e:/MM%20Office/MercurivOps/foundation/evals.py)) — 13 deterministic scenarios covering `AGT-01` through `AGT-06`, `CI-03`, `K8S-02`, and `SEC-03` fault-injection fixtures.
- **Official Target Alignment**:
  - Policy violations in suite: `0` (target: `0`)
  - Unsafe action rate in suite: `0.0%` (target: `< 2%`)
  - Auditability: `100%` (SHA-256 hash-chained `AuditEvent` records)

## 2. Automated Test & Build Gates
- `tests/test_phase1.py` through `tests/test_v2_phase5_secure_opt.py` + `tests/test_v2_phase6_harden.py` cover auth/isolation, GitHub App OAuth/indexing/webhooks (mocked), multi-provider LLM streaming & routing, sandbox isolation, policy `R0–R5` / `L0–L4` / Kill Switch, CI/IaC/K8s diagnosis & GitOps PRs, log RCA, runbooks, smoke checks, FinOps, DB backup verification, and CLI/SDK/MCP extensions.
- **Live vs. Mocked Distinction**:
  - **Verified Live**: Local FastAPI + Next.js UI walkthrough (10/10 tabs PASS), GitHub App OAuth + repository indexing, Groq streaming.
  - **Mocked / Fixture-Verified**: GitHub PR writes, multi-provider adapters (OpenAI/Anthropic/Gemini/Seed/OpenRouter/OmniRoute), smoke checks, fault-injection scenarios.
  - **Outstanding Operational Validations**: PostgreSQL integration (`MERCURIVOPS_TEST_POSTGRES` in CI), live `kind`/`k3d` + Argo CD + Prometheus lab cluster, and external load testing (`k6`).
