# P0 evidence and gate report

Verdict: `PRODUCT_ARCHITECTURE_REVIEW_COMPLETE_OWNER_DECISION_REQUIRED`. The review and decision package are complete; live intelligence and commercial qualification remain incomplete. PASS for a review gate means the assessment/design was actually performed, not that its proposed solution is implemented.

Baseline: `2c5f07f458b40bfb00e6cc5d19f8eadbf4a86b0e`, initially clean on codex/product-recovery. Review-only local commit is recorded in Git history and delivery response. No runtime/schema migration, vendor registration, model/provider invocation, remote/push or deployment occurred. P1 and R1.3 did not start.

## Actual checks

- Source inspection: entry points, direct/graph/run/resume paths, installed framework construction, model protocols, tools/memory/research, connectors/accounts/grants, durable operations/Mage claims, local execution, web/native screens and CI/build contracts. [Anchors](source-evidence.md), [measurements](evidence/source-measurements.json).
- New unmocked local web/API probe: **13 checked observations**, no page errors. Synthetic account/workspace and model-free conversation; reload, connector directory, projects, theme, small viewport, first keyboard focus and missing-session return. PASS here means the asserted observed behavior occurred; it is not a usability score or meaningful model answer. [Results](evidence/ux-observations.json).
- New focused UX details: **four checks** for settled unconfigured GitHub state, disclosed model setup, computed theme sample and CSS zoom. These are separate from the first journey. [Results](evidence/ux-details.json). Style sample is not contrast certification; CSS zoom is not comprehensive browser accessibility.
- Initial probe failures are preserved as diagnostic evidence: wrong assumption that registration automatically opens a workspace, incorrect assertion that an empty composer Send should be enabled, and a summary queried using the wrong ARIA role. These were corrected in the probe, not the product. No application failure was relabeled as PASS. A Windows disposable SQLite cleanup failure is retained in the third runner log; later runs use bounded cleanup retries and stopped owned servers. The explicitly owned leftover directory was subsequently removed after verifying its resolved path. [Initial attempts](evidence/ux-initial-probe.json), [second](evidence/ux-probe-2.json), [third](evidence/ux-probe-3.json), [deferred cleanup](evidence/deferred-cleanup.json).
- Four representative screenshots were visually inspected; supporting availability screenshot also retained. [Fresh chat](evidence/fresh-home.png), [connectors](evidence/connector-discovery.png), [settings](evidence/settings-dark.png), [small screen](evidence/mobile-home.png), [unconfigured consent](evidence/github-unavailable.png).
- Current primary-source research performed; no paid comparative harness experiment. [References and trade-offs](08-build-vs-adopt.md).
- Integrity, referenced paths, declared review gates and publication scan checked; [handoff results](evidence/review-checks.json). Product source bytes matched baseline; no broad regression was rerun. Owned disposable servers stopped. [Cleanup](evidence/ux-cleanup.json).

Historical results **reused, not rerun**: R1.1 PostgreSQL/backup/concurrency qualification; R1.2 505 current backend cases with executed passing evidence through original failed run plus corrections, 11 fixture and 32 integrated browser tests, native packaged journey, offline image smoke and source hashes. The original full R1.2 run remains failed. Native OIDC and live consent are not covered by that historical native journey. [R1.2 report](../r1.2/07-verification-and-open-gates.md).

## Independent review gates

| Gate | Status | Evidence / limit |
|---|---|---|
| A Actual implementation inspected | PASS | Source anchors, baseline/versions and measurements |
| B Architectural criticism | PASS | Sixteen prioritized findings; no invented critical exploit |
| C Actual first-time experience | PASS | Real local fresh-account journey, observed readiness/consent blockers; meaningful live result NOT_RUN |
| D Frontend/desktop complexity | PASS | Shared source/routes and screenshots assessed; native historical run reused, not freshly launched |
| E Harness/model-driven behavior | PARTIAL | Actual call paths and defaults inspected; no real-model quality or comparative benchmark |
| F Engines/skills disposition | PASS | Concrete family disposition; removal is conditional on callers/parity |
| G Connector/account architecture | PASS | Definitions, accounts, resources, grants, UI and MCP boundary inspected; live consent NOT_RUN |
| H Backend/persistence complexity | PASS | Current code dimensions and authorities assessed; no destructive migration |
| I Identity/credential review | PASS | Current checks and distributed guards reviewed; external independent security audit remains open |
| J Execution/sandbox alternatives | PASS | Existing scopes/crash gap plus maintained isolation candidates evaluated; hostile execution not qualified |
| K Agent evaluation strategy | PASS | Independent outcomes, metrics and fair-comparison protocol designed; real evaluations NOT_RUN |
| L Current technical references | PASS | Official docs/repositories reviewed with date, licensing caveats and limitations |
| M Build versus adopt | PASS | Concrete retain/adopt/defer decisions; vendors not selected |
| N Architecture alternatives | PASS | A–D compared; B recommended with C/D reconsideration criteria |
| O Target product specification | PASS | Initial audience hypothesis, understand/investigate/improve and business-model alternatives |
| P Safe migration proposal | PASS | Dependencies, preserved contracts, risks, checks and rollback sequence |
| Q Commercial roadmap | PASS | Outcome stages and release-specific requirements; no demand/revenue claim |
| R Qualified guarantees preserved | PASS | Runtime/schema unchanged; source integrity and no broad test rerun |
| S Release blockers documented | PASS | List below explicitly remains open |
| T Evidence integrity | PASS | Executed/local/historical/proposed separated; original probe failures retained and source hashes checked |

E remains PARTIAL because source inspection cannot measure unfamiliar-task intelligence. That missing qualification is explicitly designed and budget-gated, not concealed by the review-complete verdict. No architecture option has measured superiority.

## Open release requirements

Carry forward: live production IdP; native OIDC; managed key/secure broker and recovery; provider token lifecycle and genuine external consent; durable whole-run budgets; exhaustive model conformance; hosted model live verification; agent-quality benchmarks; Mage claimed-operation recovery; external-operation fencing; hardened hosted execution; private artifact storage; restore-time authorization reconciliation; full-system DR; reproducible normal dependency-fetch image build; final complete release-candidate regression; hosted CI; signed desktop and secure updates where applicable; exposed credential rotation confirmation; authorized private Git destination; production OpenTelemetry/Prometheus/Grafana qualification; operational ownership; customer onboarding/feedback; complete export/deletion lifecycle.

No prior local guarantee is reopened without contradictory evidence. The Anthropic transport mismatch, delayed graph events and first-use friction are source/local findings; R1.1 PostgreSQL integrity is not contradicted. R1.2 snapshot restore remains valid only for captured revocations, not post-snapshot authority.

Owner decisions: approve Option B or choose another option; select first audience/workflow; decide model commercial policy; approve later bounded real-model/provider budget and data access; choose credential/identity/isolation components after review. Next execution recommendation is the bounded readiness/model-contract slice in [13](13-migration-and-correction-plan.md), not automatic R1.3 or a broad v5 rewrite.

## Reproduction

The evidence directory includes isolated Python/Playwright reproduction scripts using installed dependencies. Copy `inspect-current.py`, `run-ux.py`, `ux-probe.mjs` and `ux-details.mjs` to ignored `artifacts/product-reset/`, set PYTHONPATH to the repository root, then use `.venv-agent/Scripts/python.exe artifacts/product-reset/inspect-current.py`, `run-ux.py`, and `run-ux.py ux-details.mjs`. They require the existing unchanged Next.js production build and installed Edge; ports 3100/8100 must be free. They refuse to replace existing listeners, use synthetic test-mode SQLite and fresh generated passwords, remove provider/model credentials from subprocess environment and prevent external browser requests. They are diagnostics, not a replacement for release acceptance. Do not install dependencies or rebuild automatically merely to reproduce the review.
