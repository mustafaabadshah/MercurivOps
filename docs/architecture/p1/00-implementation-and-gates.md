# P1 first use and model gateway

Verdict: **P1_FIRST_USE_AND_MODEL_GATEWAY_LOCAL_VERIFIED** (2026-12-13). All P1 gates pass within the controlled local scope below. This is not live model or commercial release qualification.

Started clean on `codex/product-recovery` at `eef41e421df841f3951f66183d84eb2e0ad91bf4`. Implementation commit: `74b6afe0a9f2f500f65e94149f0990119605ac65`. The documentation/evidence commit containing this report follows it; its exact identity and final Git status are reported at handoff. The owner authorized Option B / Architecture v4.1, P1 and local commits. No provider/model installation, paid call, account consent, deployment, remote configuration or push occurred. No Git remote is configured. P2 is preparation only and has not started.

Implemented one model resolution contract over the existing registry and encrypted workspace configuration; native Anthropic SDK support; current model readiness without paid probes; explicit evidence mode; default personal workspace and later owner naming; concise setup with in-memory draft preservation; optional name-only context projects; truthful buffered activity labels. No persistence schema migration or authorization weakening was introduced.

The original unconfigured first-use behavior is established by P0's unchanged starting-source walkthrough. P1 compatibility runs reproduced legacy assumptions: fixtures implicitly selected local evidence and the model adapter had diverged from native protocol handling. Fixture setup now explicitly selects evidence mode; missing-configuration denial is independently tested. Maintained Anthropic SDK wire tests exposed its installed httpx2/bearer contract; test expectations were corrected from an older client assumption without changing credential assertions.

New browser checks found implicit-label lookup ambiguity, an overly broad alert selector, modal focus escape and a narrow-composer overflow. Labels/selectors were corrected and actual focus/layout defects fixed. Original failed logs remain preserved; successful corrections do not reclassify those runs.

The final returning-user browser check found that workspace rename needed PATCH in the existing exact-origin CORS allowlist. PATCH was added without changing owner policy or CSRF enforcement; both API and browser corrections passed. The packaged desktop's first restart assertion ran during its opening splash; the harness now waits up to 15 seconds for the exact application title. The same executable then passed the full controlled native journey. The original failure log and screenshot remain preserved.

The model setup saves configuration without calling a provider or submitting the question. Registration-to-chat interactions drop from six to four in the controlled journey. Setup-to-controlled-response uses ten actions; it is not a measured live-model activation time. Real model effectiveness and meaningful-response timing remain NOT_RUN.

## Verification

There are **259 distinct backend cases with passing evidence** across the affected selection and targeted corrections, with no unresolved selected failures. This is a reconciled set, not one fresh all-green run. The main 231-case run returned exit 1 with 230 passes and one independent-process fixture still relying on implicit Local evidence. The corrected M35 case passed in the subsequent delta. That delta returned 26 passes and one rename-test expectation failure (existing owner policy deliberately returns privacy-preserving 404, not 403); the corrected expectation and final metadata checks passed. The remaining seven fixture modules returned 27 passes, overlapping one previously selected case.

The main run preceded the final owner-name, mode-aware readiness and early model-denial changes. Unchanged core evidence is reused; the 27-case gateway/M35/metadata delta, final two metadata cases and affected browser correction cover the changes. No fresh full-suite or release-candidate pass is claimed. [Case-level reconciliation](evidence/test-accounting.json) records each case's latest selected result. Original failures, runner outputs, hashes and reproducible entrypoints are in the [evidence index](evidence/README.md).

Actual PostgreSQL verification includes 36 cases: 27 R1.1 PostgreSQL, six R1.2 PostgreSQL, one R1.2 restore/revocation, one Phase 1 PostgreSQL schema case and one new concurrent personal-workspace case across independent application instances. No migration changed. The existing dedicated PostgreSQL 17.7 container was reused at 384 MiB / one CPU; final leftover temporary-database count was zero and the container is stopped. Full-system disaster recovery remains open.

The three current P1 browser cases have passing evidence (two in the final-state run, the renamed-workspace correction in its one-case rerun). Eleven existing mocked browser cases passed; 32 integrated legacy cases were intentionally unselected in that run. Packaged Windows native acceptance passed registration, persistent project/conversation, connection/grants, exact approval, independent worker/read receipt, restart, responsive themes/navigation, revocation and sign-out against a controlled Mage provider. Shared web/native builds, TypeScript, Ruff and prototype syntax checks passed. A nonblocking installed Pydantic alias warning remains recorded. The sandbox-only preflight RAM query failed; the owner-context preflight passed with 1.22 GiB available. No expensive checks were run concurrently.

## Acceptance gates

| Gate | Status | Required evidence |
|---|---|---|
| A Model resolution/protocol | PASS | Controlled direct requests for nine providers; native/OpenAI bound-tool SDK requests; exact selected model identity. Live/per-model qualification open |
| B Honest readiness | PASS | Current scoped configuration and mode-aware Send check; no paid render/setup probe or verified-connectivity claim |
| C Setup/draft preservation | PASS | Disposable account in the real app; modal cancellation, keyboard/focus and advanced-settings return |
| D Identity/no silent fallback | PASS | Missing-key/unknown-provider denial, explicit routes/evidence/fallback, no heuristic model replacement |
| E General/returning conversations | PASS | No mandatory project, persisted reload, optional context project and later workspace naming |
| F Truthful activity | PASS | No invented verification; buffered tool outcomes explicitly retrospective. Full live events remain P2 |
| G Tenant/key/authorization | PASS | Current scoped keys and removal, no ambient paid key; owner, foreign-workspace, revocation, CSRF and session regressions |
| H PostgreSQL/durable runs | PASS | 36 actual PostgreSQL cases including independent-app creation concurrency; existing checkpoint/run qualification retained |
| I Shared web/native | PASS | Production frontend builds, three P1 browser journeys, 11 existing mocked cases and packaged native controlled journey |
| J Integrity/traceability | PASS | Case-level accounting, original failures, source/capture hashes, current index and ADR-030; independent reviews still open |

## UX evidence

Captured from the real local app with controlled provider responses; password input is masked. These were visually inspected, including the narrow composer and native approval surface.

![Model setup preserves the unsent objective](evidence/model-setup.png)

[Controlled answer](evidence/controlled-response.png) · [Narrow composer](evidence/narrow-composer.png) · [Provider error retains draft](evidence/provider-error.png) · [Native approval](evidence/native-approval.png) · [Native compact dark chat](evidence/native-compact.png)

## Open external gates

Live OIDC/native OIDC; managed keys/broker recovery and provider refresh; genuine external consent; durable whole-run budgets/entitlements; live model verification and agent-quality benchmarks; Mage stale-dispatch recovery/provider fencing; hostile hosted execution; private artifacts; restore-time authorization reconciliation/full-system recovery; reproducible normal image build; complete final release-candidate acceptance; hosted CI; signed desktop; exposed DeepSeek credential rotation confirmation; authorized private Git destination; OpenTelemetry/Prometheus/Grafana qualification; independent security/architecture review and commercial operational readiness remain open.

Recommended next phase: separately authorize bounded P2 discovery, actual events/cancellation and durable allowance integration using the existing run identity. No broad connector migration, hosted execution expansion or automatic P2 start.

[Model contract](01-model-contract-and-conformance.md) · [UX and P2 entry](02-first-use-and-p2-entry.md) · [Current architecture](../adr/ADR-030-v4-1-agent-native-product-consolidation.md)
