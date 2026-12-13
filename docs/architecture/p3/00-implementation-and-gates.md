# P3 account-first connected engineering

Status: implementation in progress, starting clean at `e2620e0b63c1b97dcdf8374baf501540e97cc298` on `codex/product-recovery`. P2 is accepted locally at implementation `f982170`; its evidence is retained. Architecture v4.1 / ADR-030, canonical R1.2 authorization and P2 allowances remain authoritative. No P4 start is authorized.

Implementation sequence: (1) GitHub read semantics and scoped credential lifecycle; (2) resource grants, repository/project associations and attributable investigation; (3) functional shared Connectors management; (4) PostgreSQL/security, web/native qualification and owner live-read prerequisites. Full P3 acceptance remains open.

The existing AccountOAuthAttempt, SelfServiceConnectionRecord, ResourceGrantRecord, Repository and project-source records are the starting authorities. Their current gaps include provider/account versus repository scope, implicit legacy GitHub credential lookup, unversioned account-token resolution and incomplete restore restrictions. New account/credential authorities will not be introduced merely to rename these concepts.

The reference direction uses verified GitHub App user tokens for read-only engineering, with current user/app/installation/resource intersection checked independently from platform sign-in. Repository selection is a separate grant. Existing provider-specific adapters retain their own constraints. Managed key protection, genuine consent and live token lifecycle remain unqualified; production credential use must fail closed rather than treating encrypted local files as managed infrastructure.

Only existing dependencies, controlled fixtures, disposable local databases, local builds/tests and local commits are authorized. External registration/consent, private repository access, live models, paid usage, external writes, new installations/downloads, remotes and push remain outside scope. Independent security/architecture review and all inherited release gates remain open.

## December 13 continuation checkpoint

Verdict: `P3_PARTIAL_CONTINUATION_REQUIRED`.

Delivered: purpose-bound one-use authorization handoffs; serialized version-checked refresh with provider identity verification; production local-broker refusal; canonical selected-repository read grants; independently hashed commit-pinned reads with current authority checks; explicit per-resource delegation and revoke behavior; functional GitHub repository access management in the shared Connectors view; removal of planned-only provider cards. No schema or migration head changed.

The affected backend selection passed **67 cases**. After the final platform-credential recheck, the GitHub route selection passed **5 cases**, four overlapping with the 67-case selection: **68 distinct cases**, not 72 and not a fresh whole-project regression. Original earlier failures remain in local artifacts: the initial lifecycle run had 40 passes and two failures because legacy fixtures expected the pre-refresh token during the newly required identity recheck; those exact expectations were corrected, not removed. Final selected executions reported no skips or warnings. The new callback Annotated Query declaration avoids the previously observed unused-alias warning without upgrading dependencies.

Next.js production build, TypeScript check, affected Ruff, prototype Python/JavaScript syntax and Git diff whitespace checks passed. The final-source controlled browser run passed **2 cases** against the real local backend and production frontend, with no skips; its Node environment emitted a NO_COLOR/FORCE_COLOR warning. See [checkpoint evidence](evidence/checkpoint.json). These counts must not be added to historical P2 results.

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
