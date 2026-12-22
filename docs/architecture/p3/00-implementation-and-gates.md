# P3 account-first connected engineering

> **Reconciliation (2026-12-15):** This header is superseded by the closure verdict below (`P3_ACCOUNT_FIRST_CONNECTED_ENGINEERING_LOCAL_VERIFIED_LIVE_GATE_OPEN`, section "December 14 P3 closure & P3-L credential foundation after 3ae3ac1") and later phases. P4 and P5 have since started ([P4](../p4/00-agent-intelligence-and-economics.md), [P5](../p5/00-governed-execution-recovery.md)); P3-L has functional live staging evidence at `5ab1ded` while production remains external; local GitHub/GitLab.com OAuth authorization-code/PKCE/state/callback and `USER`/`PROJECT`/`ORGANIZATION` sharing are implemented. Reconciled P3 backend result: 631 passed, 9 skipped, 0 failed across 120 files from 7 batches (not one uninterrupted run). No remote is configured and final HEAD acceptance is NOT RUN; see [CURRENT](../../CURRENT.md).

Status (historical, original checkpoint): implementation in progress, starting clean at `e2620e0b63c1b97dcdf8374baf501540e97cc298` on `codex/product-recovery`. P2 is accepted locally at implementation `f982170`; its evidence is retained. Architecture v4.1 / ADR-030, canonical R1.2 authorization and P2 allowances remain authoritative. No P4 start is authorized.

Implementation sequence: (1) GitHub read semantics and scoped credential lifecycle; (2) resource grants, repository/project associations and attributable investigation; (3) functional shared Connectors management; (4) PostgreSQL/security, web/native qualification and owner live-read prerequisites. Full P3 acceptance remains open.

The existing AccountOAuthAttempt, SelfServiceConnectionRecord, ResourceGrantRecord, Repository and project-source records are the starting authorities. Their current gaps include provider/account versus repository scope, implicit legacy GitHub credential lookup, unversioned account-token resolution and incomplete restore restrictions. New account/credential authorities will not be introduced merely to rename these concepts.

The reference direction uses verified GitHub App user tokens for read-only engineering, with current user/app/installation/resource intersection checked independently from platform sign-in. Repository selection is a separate grant. Existing provider-specific adapters retain their own constraints. Managed key protection, genuine consent and live token lifecycle remain unqualified; production credential use must fail closed rather than treating encrypted local files as managed infrastructure.

Only existing dependencies, controlled fixtures, disposable local databases, local builds/tests and local commits are authorized. External registration/consent, private repository access, live models, paid usage, external writes, new installations/downloads, remotes and push remain outside scope. Independent security/architecture review and all inherited release gates remain open.

## December 14 final continuation after 69cd376 (Gemini Hydrogen)

Verdict: `P3_PARTIAL_CONTINUATION_REQUIRED` (P4 remains `NOT STARTED`).

Implemented after `69cd376`:
- **Workstream A (Contextual Chat & Optional Project Association)**: Added additive Alembic migration `p3_001` (`migrations/versions/p3_001_account_context.py`, updating `foundation/persistence.py` `SCHEMA_REVISION = "p3_001"`) with `conversations.account_resource_id`, `project_sources.connection_id`, and `project_sources.resource_id`. Added `GET /workspaces/{workspace_id}/account-resources`, `PUT /workspaces/{workspace_id}/conversations/{conversation_id}/context`, `POST /workspaces/{workspace_id}/projects/{project_id}/sources/account-repository`, and `DELETE /workspaces/{workspace_id}/projects/{project_id}/sources/{source_id}` (detaching without revoking underlying connections or grants). Updated `ChatInput` / `chat()` / `project_source_access` to re-verify current grant and connection authority on every turn and reload.
- **Workstream B (Personal, Project & Organization Sharing)**: Extended `ConnectionShareBody`, `share_v31_connection`, `ResourceGrantView`, `compute_effective_authority`, `authorize_grant`, `connection_visible`, and `github_account_routes` to support `USER`, `PROJECT`, and `ORGANIZATION` sharing scopes while keeping personal connections private by default and invalidating derived shares on source-grant revocation.
- **Workstream C (Restore-Generation Protection)**: Added out-of-DB `recovery_generation.json` and `advance_recovery_generation()` to `UniversalCredentialBroker`, binding `recovery_generation` into authenticated Fernet payloads and failing closed (`RESTORE_QUARANTINED`) when stale credentials are resolved or rotated after a snapshot restore epoch bump. Added `tests/test_p3_postgres_lifecycle.py` for PostgreSQL revoke-during-refresh and restore quarantine.
- **Workstream G (Shared Web UI)**: Extended `workspace-api.ts`, `use-conversation.ts`, `chat-view.tsx` (`ContextPicker` with account-qualified `Connected repositories` and `Save to new project`), and `github-account-resources.tsx` (`Share repository access` for `USER`/`PROJECT`/`ORGANIZATION` scopes and `Revoke share`).

Executed verification on final source:
- `.\scripts\verify.ps1 -Mode preflight`: **PASS** (`ruff check`, `py_compile server.py`, `node --check web/app.js`, `tsc --noEmit`).
- `npm --prefix apps/web run build`: **PASS** (Next.js 16.5.0 production build).
- `node run-browser-tests.mjs --backend account-workspace.spec.ts`: **3 passed (20.3s)** (GitHub repository access/revoke, GitLab OAuth/Chat/disconnect, and contextual GitHub Chat + `ORGANIZATION` share/revoke + `Save to new project` + reload).
- `.\scripts\verify.ps1 -Mode focused` across 8 suites (`test_p3_continuation_acceptance.py`, `test_p3_engineering.py`, `test_p3_github_account_routes.py`, `test_p3_multiple_accounts.py`, `test_p3_account_lifecycle.py`, `test_p3_github_reads.py`, `test_product_account_oauth.py`, `test_r11_data_foundation.py`): **57 passed in 79.68s** (including Alembic `p3_001` fresh/repeat/upgrade/drift tests and deterministic concurrent revocation barrier).
- **Not run in this session**: PostgreSQL lifecycle/acceptance (`test_p3_postgres_lifecycle.py`, full `verify.ps1 -Mode acceptance` with PostgreSQL) — Docker daemon was stopped (`MERCURIVOPS_TEST_POSTGRES` unset); packaged Windows Tauri native build/journey on the updated frontend inputs.

## December 14 final qualification after 88ee314 (Gemini Hydrogen)

Verdict: `P3_PARTIAL_CONTINUATION_REQUIRED` (P4 remains `NOT STARTED`).

Confirmed defects found and fixed during final qualification:
1. **Restore-generation missing-authority fail-closed gap** ([connection_broker.py](../../../foundation/v3/connection_broker.py)): `_load_recovery_generation()` previously returned `1` if `recovery_generation.json` was missing even when `broker_records.json` already existed. Fixed to raise `PermissionError("RESTORE_QUARANTINED: Recovery generation authority is missing while credential records exist.")` whenever `broker_records.json` exists and `recovery_generation.json` is absent, and to initialize `recovery_generation.json` on first `store_secret`.
2. **User-bound grant compatibility regression** ([connection_broker.py](../../../foundation/v3/connection_broker.py)): `compute_effective_authority()` rejected legacy user-bound grants (e.g., Mage) whose `ResourceGrantView.subject_scope` defaulted to `"PROJECT"` while `actor_id` was the user ID rather than `"project:<id>"`. Fixed to distinguish `"project:<id>"` project-wide shares from user-bound grants, restoring Mage/native compatibility.
3. **Permanent workflow-first policy** ([AGENTS.md](../../../AGENTS.md)): Added concise workflow-first verification policy.

Final qualification evidence (current source):
- `.\scripts\verify.ps1 -Mode preflight`: **PASS** (`ruff check`, `py_compile server.py`, `node --check web/app.js`, `tsc --noEmit`).
- **PostgreSQL & Restore Security Batch** (`.\scripts\verify.ps1 -Mode security` with `mercurivops-r11-postgres`): **49 passed in 498.78s (0:08:18)** across `test_p3_postgres_lifecycle.py` (including actual `pg_dump` + `psql` snapshot restore into an isolated disposable DB), `test_p3_refresh_postgres.py`, `test_r11_postgres.py`, `test_r12_postgres.py`, `test_r12_restore_revocation.py`, `test_p2_allowance_postgres.py`, `test_p2_events_postgres.py`, and `test_p1_postgres.py`. `mercurivops-r11-postgres` was stopped cleanly afterward.
- **P3, Authorization, Sharing, Mage Compatibility & Migration Batch** (`.\scripts\verify.ps1 -Mode focused`): **113 passed in 211.61s (0:03:31)** across `test_p3_continuation_acceptance.py`, `test_p3_engineering.py`, `test_p3_github_account_routes.py`, `test_p3_multiple_accounts.py`, `test_p3_account_lifecycle.py`, `test_p3_github_reads.py`, `test_product_account_oauth.py`, `test_r11_data_foundation.py`, `test_r12_authorization.py`, `test_m61_1_mage_execution.py`, `test_m63_1_connection_sharing.py`, and `test_m63_1_chat_exclusions.py`.
- **Web Production Build & Playwright Journeys**: `npm --prefix apps/web run build` **PASS**; `node run-browser-tests.mjs --backend account-workspace.spec.ts` **3 passed (20.3s)**.
- **Packaged Windows Desktop Build & Native Workflow**: `npm --prefix apps/desktop run build` **PASS**; `cargo build --offline --locked --features custom-protocol` **PASS** (44.60s; executable SHA-256 `8f02f63ee0dc5191f7ac58e4ac0dfc3470a9fd7ff06ee96c47e8c8bcbe584c74`); `apps/desktop/tests/native_mage_workflow.py` **PASS** (`I, A, B, C, D, E, F, M, G` markers verified, 1m24s).
- **Open local boundary (why Gate N remains PARTIAL)**: Unbroken single-run `verify.ps1 -Mode acceptance` across all ~592 tests was interrupted twice by host server restarts (~5–35 min), so backend coverage on final source is reconciled (`49` PostgreSQL + `113` P3/auth/sharing/Mage/migration = `162` fresh executed cases) rather than a single unbroken full-suite run; `native_mage_workflow.py` exercises the retained Mage native journey rather than a dedicated native GitHub-account script. External P3-L live gates remain `BLOCKED — EXTERNAL`.

## December 14 P3 closure & P3-L credential foundation after 3ae3ac1 (Gemini Hydrogen)

Verdicts:
- **P3:** `P3_ACCOUNT_FIRST_CONNECTED_ENGINEERING_LOCAL_VERIFIED_LIVE_GATE_OPEN`
- **P3-L:** `BLOCKED — EXTERNAL` (provider-independent production credential contract implemented locally; concrete managed KMS, secret service, external recovery authority, and GitHub App registration remain external)
- **P4:** `NOT STARTED`

Implemented and qualified after `3ae3ac1`:
- **P3-L Production Credential Foundation** ([production_credentials.py](../../../foundation/v3/production_credentials.py), [connection_broker.py](../../../foundation/v3/connection_broker.py), [06-live-read-only-prerequisites.md](06-live-read-only-prerequisites.md)): Added `ProductionCredentialConfig`, `ManagedKeyProtector`, `PrivateEnvelopeStore`, `ExternalRecoveryAuthority`, and `ManagedEnvelopeBrokerBackend` using AES-256-GCM envelope encryption with full AEAD AAD (`workspace_id`, `owner_id`, `connection_id`, `provider_id`, `purpose`, `version`, `recovery_generation`, `kms_key_id`, `workload_identity`), CAS rotation, one-use OAuth handoffs, and external recovery-generation quarantine. Wired into `UniversalCredentialBroker` so production mode fails closed whenever managed protection or external recovery authority is absent. Qualified with controlled doubles (`tests/test_p3l_production_credentials.py` + `tests/test_p3_broker.py`: **8 passed in 6.04s**).
- **Packaged Windows Native GitHub Journey** ([native_github_workflow.py](../../../apps/desktop/tests/native_github_workflow.py)): Executed against packaged `mercurivops-desktop.exe` (`SHA-256: 8f02f63ee0dc5191f7ac58e4ac0dfc3470a9fd7ff06ee96c47e8c8bcbe584c74`), verifying launch/sign-in, GitHub OAuth connection, repository grant, General Chat `github.account.repository.read` discovery, `Save to new project`, app restart/reauthentication persistence, and disconnect denial (`A–F` markers passed in 58s).
- **Resumable Reconciled Backend Regression (all 120 `tests/test_*.py` files):**
  - PostgreSQL security & restore batch (`security`): **49 passed in 498.78s**
  - P3, authorization, sharing, Mage & migration batch (`focused`): **113 passed in 211.61s**
  - P3-L production credentials & broker (`focused`): **8 passed in 6.04s**
  - Batch 1 (`M30–M49`, 25 files, `focused`): **134 passed in 330.56s**
  - Batch 2 (`M50–M60`, 22 files, `focused`): **65 passed in 328.72s**
  - Batch 3 (`M61–M63`, 21 files, `focused`): **121 passed in 294.81s**
  - Batch 4 (`P1–P2, Phase, R0–R12, Recovery, V2`, 30 files, `focused`): **141 passed, 9 `postgres`-marked skipped in 183.87s**
  - **Total reconciled:** **631 passed, 9 skipped, 0 failed** across all 120 test files (distinct from a single uninterrupted release-candidate run).

## December 14 continuation after a5196b8

Continuation after `a5196b8`: the typed GitHub account capability is now integrated with existing progressive disclosure and the connector gateway. It lists current canonical grants and reads repository metadata, branches, commits, pinned files, pull requests, workflows, runs, jobs, checks and bounded job logs. Provider identity and current authority are rechecked during network reads. Signed log destinations are restricted, public-DNS pinned, fetched without provider Authorization and never returned to the model. Additional redirects are refused. Unknown download hosts remain denied pending live qualification.

An actual controlled Deep Agents turn discovers the capability and retrieves run/workflow/job/log evidence for a known CI failure. Another case revokes the connection after discovery and denies the stale source tool before provider access. Scripted output establishes tool/evidence contracts, not real-model intelligence. Current GitHub account reads use the existing connector gateway's policy and output limits, plus P2 cancellation/deadline checks.

Explicit additional-account authorization now retains independent immutable provider identities, reuses an existing identity on reconnect and preserves sharing scope. The new choice is bound inside the one-use broker handoff; a client cannot supply an external identity. Adoption serializes on the current workspace member row. Controlled backend and browser cases cover two identities and independent disconnect. The shared Chat Tools selector can exclude the aggregate GitHub repository tool group.

Actual PostgreSQL qualification now proves two independent refresh processes settle one rotating token exchange: a blocked writer is observed in pg_stat_activity before releasing the first worker, both return the same new token, durable credential version becomes 2, and version 1 is denied. This does not close the remaining invalid-grant/revoke-during-refresh, restore-generation or full reconciliation gates.

The [performance summary](07-engineering-performance.md) records historical JUnit analysis and focused timings. No new full regression was launched for profiling. Gate I and J now have controlled runtime evidence; G, M and N remain partial. Contextual Chat repository/project selection, optional project creation/detachment, full project/organization sharing, restore-generation quarantine, broader lifecycle negatives and final frozen-source integrated acceptance remain pending. P3 verdict remains partial; P4 has not started. The original checkpoint below remains preserved historical evidence.

Web production build and both expanded account browser journeys passed. The correctly packaged Windows compatibility journey also passed with executable SHA-256 `4f176fc63e204c04f8c6acb0245c680ff168c9e99874b534ec850593dd0bed0f`; it exercises retained Mage/native governance, not the entire new GitHub native journey. The first native attempt rejected a development build missing custom-protocol before workflow execution; both original and corrected evidence remain. No assertion was weakened. Final transport hardening additionally rejects compressed log downloads and suppresses credential-bearing HTTP diagnostics using context-local filters; unrelated concurrent request logging and audit/runtime events remain enabled.

The [continuation accounting](evidence/continuation-performance.json) contains exact per-run cases, timings, exits, source/capture hashes and the actual desktop artifact identity. Runs overlap and source evolved; no fresh all-green whole-project result is claimed. The previous 68-case checkpoint is not added to continuation counts. The PostgreSQL fixture completed cleanup, its dedicated container is stopped, and owned test listeners were verified absent.

## December 13 checkpoint — a5196b8

Verdict: `P3_PARTIAL_CONTINUATION_REQUIRED`.

Delivered: purpose-bound one-use authorization handoffs; serialized version-checked refresh with provider identity verification; production local-broker refusal; canonical selected-repository read grants; independently hashed commit-pinned reads with current authority checks; explicit per-resource delegation and revoke behavior; functional GitHub repository access management in the shared Connectors view; removal of planned-only provider cards. No schema or migration head changed.

The affected backend selection passed **67 cases**. After the final platform-credential recheck, the GitHub route selection passed **5 cases**, four overlapping with the 67-case selection: **68 distinct cases**, not 72 and not a fresh whole-project regression. Original earlier failures remain in local artifacts: the initial lifecycle run had 40 passes and two failures because legacy fixtures expected the pre-refresh token during the newly required identity recheck; those exact expectations were corrected, not removed. Final selected executions reported no skips or warnings. The new callback Annotated Query declaration avoids the previously observed unused-alias warning without upgrading dependencies.

Next.js production build, TypeScript check, affected Ruff, prototype Python/JavaScript syntax and Git diff whitespace checks passed. The final-source controlled browser run passed **2 cases** against the real local backend and production frontend, with no skips; its Node environment emitted a NO_COLOR/FORCE_COLOR warning. See [checkpoint evidence](evidence/checkpoint.json). These counts must not be added to historical P2 results.

**Historical gate table (December 13 checkpoint — retained as historical evidence, not current status):**

| Gate | Current status / remaining boundary |
|---|---|
| A account-first architecture | PARTIAL — authoritative records reused; multi-account and contextual project association pending |
| B controlled GitHub authorization | LOCAL SLICE VERIFIED — PKCE, session/state, immutable identity, handoff replay and callback cancellation; live consent NOT RUN |
| C least-privilege discovery | LOCAL SLICE VERIFIED — verified App/read-only installation and immutable repository; complete engineering read set pending |
| D scoped broker | PARTIAL — local scope/version/purpose/expiry checks; managed production service unavailable |
| E token lifecycle | PARTIAL — controlled refresh and independent-process single-use; independent PostgreSQL refresh races pending |
| F recovery restrictions | PARTIAL — database-only replay/stale secret denied and production blocked; complete restore quarantine/reconciliation pending |
| G sharing | PARTIAL — explicit user delegation and source revocation verified; project/organization UX and qualification pending |
| H revoke/provider change | PARTIAL — tested current resource/grant/session denial; full resumed/cache/index path qualification pending |
| I P2 runtime integration | NOT RUN for new GitHub account capability — discovery/invocation not yet wired |
| J connected investigation | NOT RUN — Actions/logs and attributable CI diagnosis pending |
| K Connectors UX | PARTIAL — functional selected-resource controls and backend browser tests; contextual Chat and broad management pending |
| L provider compatibility | PARTIAL — GitLab browser and selected broker tests; complete provider compatibility pending |
| M PostgreSQL/isolation | NOT RUN for this increment — local SQLite and broker process checks do not substitute for PostgreSQL |
| N final web/native/regression | PARTIAL — web/static and affected tests passed; packaged native and final whole-project acceptance pending |
| O live prerequisites | DOCUMENTED / BLOCKED — see owner checklist; production credentials must not be used |
| P traceability | PARTIAL — current index/roadmap and checkpoint evidence updated; complete acceptance/source freeze pending |

Continue with GitHub engineering read operations and dynamic P2 integration, contextual repository/project selection, multiple-account identity semantics, project/organization sharing, restore-generation restrictions, PostgreSQL lifecycle concurrency and packaged web/native qualification. Preserve this checkpoint and original failure evidence. Do not begin P4.

## Contracts and evidence

- [Account/connector/resource contract](01-account-connector-resource-contract.md)
- [GitHub authorization/lifecycle](02-github-authorization-and-lifecycle.md)
- [Credential security/restore](03-credential-security-and-restore.md)
- [UX and investigation](04-ux-and-investigation-evidence.md)
- [Provider inventory](05-provider-compatibility-inventory.md)
- [Live prerequisites](06-live-read-only-prerequisites.md)
- [Executed checkpoint accounting and source hashes](evidence/checkpoint.json)

## External gates retained

- Live production OIDC/native OIDC.
- Managed key protection and production credential recovery.
- Genuine provider consent and live token lifecycle.
- Real-model engineering quality and cost measurements.
- Platform-managed entitlement and billing.
- Mage stale-dispatch recovery and operation fencing.
- Hardened hosted hostile-code execution.
- Private artifact storage.
- Full restore-time authorization reconciliation.
- Full-system disaster recovery.
- Reproducible normal image build.
- Final commercial release-candidate acceptance.
- Hosted CI.
- Signed desktop distribution.
- Previously exposed DeepSeek credential rotation confirmation.
- Authorized private Git destination.
- OpenTelemetry, Prometheus and Grafana.
- Independent security/architecture review.
- Commercial operational readiness.
