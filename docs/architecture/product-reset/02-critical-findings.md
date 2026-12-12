# Prioritized findings

Detailed evidence, alternatives, migration risks and verification requirements are in [findings.json](findings.json). Findings do not authorize implementation.

| ID | Severity | Evidence / established behavior | Correction |
|---|---|---|---|
| P0-01 | High | Fresh unconfigured chat returns local-evidence text; the empty composer has no visible model-readiness state. UI/API local observation | Explain model readiness before Send; provide a direct supported setup path; keep local evidence explicitly separate |
| P0-02 | High | `build_chat_model` uses ChatOpenAI for all nonlocal adapters, while direct chat has an Anthropic-specific transport. Native Anthropic `/messages` cannot be assumed OpenAI compatible | One protocol-aware model factory and capability checks, preserving explicit requested/effective identity |
| P0-03 | High | 59 baseline application tools serialize to 18,370 UTF-8 bytes before framework additions. Compact discovery exists but all these definitions still reach create_deep_agent | Relevant bounded tool exposure plus authorized discovery; measure actual model payload and task quality |
| P0-04 | High | Graph invoke completes before app.py emits recorded tool events/answer. Runtime appends “Verifying results” without requiring an independent verifier invocation | Stream actual harness events; make verification claims receipt-based; add cancel/reconnect semantics |
| P0-05 | High | TurnBudget is recreated on run/resume. Local counters exist; durable whole-run economic accounting does not | Shared durable run allowance across retries, specialists, resumes and unknown outcomes |
| P0-06 | High | Mage normal/reconcile scans cover QUEUED / RECONCILIATION_REQUIRED; committed DISPATCHING has no stale-claim sweep | Lease/attempt and observe-first recovery; do not blindly retry a trigger |
| P0-07 | High | No live identity, managed key/broker recovery or qualified hosted hostile-code execution; production broker denies absent backend | Keep commercial gates open; adopt qualified identity/key/isolation components where justified |
| P0-08 | Medium | 12,678-line app, repeated provider proposal/operation models, multiple approval/result components | Extract services behind unchanged routes; normalize common lifecycle metadata after one adapter proves compatibility |
| P0-09 | Medium | Discover shows 18 cards including five explicitly Planned; cloud setup requires a project; accounts and project instances coexist | Supported directory, reusable account→resources→project association; qualified status from evidence |
| P0-10 | Medium | Mandatory workspace name, URL-only empty project creation, hidden mode/task/model configuration, Knowledge primary navigation | Objective-first onboarding/context; contextual advanced controls, preserve permission semantics |
| P0-11 | High | Existing evaluation code is deterministic lab/contract verification; representative real-model benchmark not established | Separate agent-quality suite with independent task outcomes and measured economics |
| P0-12 | Medium | Normal image fetch failed; offline installed-package repack is development evidence; mutable image base and different CI dependency policies | Upstream artifact hashes, pinned base, repeatable isolated release build, SBOM and single CI entry point |
| P0-13 | Medium | Canonical base authority exists, but provider guards, relational/JSON consistency and credential resolution remain distributed | Typed authority context and documented additional guards; retain checks until equivalence proven |
| P0-14 | Medium | Account lifecycle/membership APIs have no matching complete customer settings UI; native OIDC absent | Progressive account/admin surfaces and web-first pilot; preserve native compatibility |
| P0-15 | Low | Proposed old architecture and internship-first PRD conflict with adopted v4 decision; multiple CI workflows repeat work | Small current-document index, archive links, affected checks during development |
| P0-16 | Medium | New expiry/audit timestamps use PostgreSQL Integer; initial fixture overflow revealed bounded range | Inventory time columns and propose additive bigint/timestamptz migration before 2038-sensitive use |

No confirmed Critical exploit was found. This is not a comprehensive penetration test. High severity includes release-blocking product/reliability gaps, not only exploitable defects. Source-derived adapter problems remain unverified against live providers; no provider rejection was fabricated.

R1.2 regression reconciliation is honest and preserved: 496 main-run passes, seven failures, 46 affected passes and a restore delta cover 505 current cases. It is **not** a final release-candidate full-suite pass. No broad regression was rerun for P0.
