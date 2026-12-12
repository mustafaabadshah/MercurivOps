# R1.2 verification and open gates

Verdict: `R1_2_IDENTITY_TENANCY_AUTHORIZATION_LOCAL_VERIFIED_EXTERNAL_GATES_OPEN`.

Local qualification is complete; independent architecture/security review and commercial gates remain open. Started clean on `codex/product-recovery` at `46b373f6970ae5024dd7ff7e445c766892ce3b74`. Implementation commit: `6e08d5c989473a5c2f9812998b47776c255adf3e`. Its following local documentation/evidence commit completes the handoff; the exact ID is in Git history and the delivery response. No remote exists. Nothing was pushed or deployed. R1.1 remains accepted and its historical evidence is unchanged. R1.3 has not started and requires separate instruction.

## Implementation and boundaries

The credential-free principal and current account/membership/grant decisions back the existing authentication, tenant, connector, graph and worker adapters. Additive `r12_001` preserves existing identities, memberships, history, checkpoints and receipts. Unknown historical memory ownership stays retained and excluded from personal reads. Domain authorization, exact approval digests and independent verification remain mandatory. See [identity](01-identity-and-session-authority.md), [tenancy](02-tenancy-and-role-model.md), [contract](03-canonical-authorization-contract.md), [grants](04-resource-grants-and-revocation.md), [integration](05-integration-and-security-matrix.md) and [lifecycle](06-account-lifecycle-and-oidc-readiness.md).

OIDC code/PKCE uses maintained PyJWT signature verification, trusted issuer/subject, one-use state, browser binding and explicit linking. Controlled RSA issuer tests passed; no live vendor was selected or registered. Email does not assign identity ownership. Production requires explicit permitted methods and HTTPS origin. Native OIDC is unavailable; native local authentication works when explicitly allowed. Legacy GitHub-only platform users require trusted linking or reviewed recovery before an OIDC-only rollout.

## Executed checks

| Check | Actual result and evidence |
|---|---|
| Full backend acceptance | **496 passed, 7 failed, zero skips**, 1042.26 seconds. Original run remains FAILED. [Case results](evidence/acceptance-backend.xml), [runner](evidence/acceptance-backend.txt) |
| Affected correction | **46 passed, zero skips**, 58.95 seconds; every failed main-run case covered. [Results](evidence/affected-correction-1.xml), [qualification](evidence/correction-qualification.json) |
| New restore delta | **1 passed**, 19.31 seconds; actual PostgreSQL dump/restore and interrupted-run denial. [Results](evidence/restore-revocation-delta.xml) |
| Current backend coverage | **505/505 current cases have executed passing evidence**, combining unchanged passes, affected correction and delta. Replaced parameter IDs excluded. This is not a new all-green full-suite execution. [Accounting](evidence/current-case-coverage.json), [collection](evidence/current-collection.txt) |
| PostgreSQL focused selection | **6 passed**: populated upgrade, independent-process revocation, suspension, checkpoint denial and concurrent final-owner protection. Included in main results; not additive. [Results](evidence/postgres-focused-2.xml) |
| Controlled identity/authority | Signature/claims/state/linking adversarial checks; invalidation, cross-tenant scope, private metadata, stale grants and bounded workers. Earlier focused selections overlap and are not additive. [Identity](evidence/identity-initial.txt), [authority](evidence/focused-authority-1.txt) |
| Web | TypeScript/build PASS; **11 fixture tests passed** and 32 integration-only cases intentionally skipped in fixture mode; separately **32 integrated tests passed** (30 workspace, one Mage, one account OAuth). [Fixture](evidence/web-fixtures.txt), [integrated](evidence/web-integration.txt), [build](evidence/web-build.txt) |
| Desktop | TypeScript/Vite and offline native builds PASS; packaged native journey PASS: bridge denials, registration, scoped grants, exact approval, independent worker, restart/history, revocation and sign-out. [Journey](evidence/native-workflow.txt), [build](evidence/native-build.txt) |
| API image | Normal dependency-fetch build FAILED following PyPI timeouts. Qualified local runtime rebuilt offline using already-installed PyJWT; no new version/download. Network-disabled smoke PASS. [Original failure](evidence/api-image-build.txt), [offline build](evidence/api-image-offline-build.txt), [provenance](evidence/offline-runtime-provenance.json), [smoke](evidence/api-image-smoke.txt) |
| Integrity/static | **132/132** image source files match host. Ruff PASS; prototype Python compile/JS syntax PASS; pip check PASS in acceptance and offline image. [Image comparison](evidence/image-source-qualification.json), [implementation manifest](evidence/implementation-source-manifest.json), [Ruff](evidence/final-ruff.txt) |
| Cleanup | Zero temporary test databases; dedicated PostgreSQL stopped; other projects' Docker resources untouched. [Result](evidence/final-cleanup.json) |

The seven main-run failures exposed compatibility regressions in project connection metadata and owner-issued root Mage grants. Sanitized PROJECT metadata is visible independently of invocation grants; PERSONAL metadata remains private. Explicit owner-issued root grants require owner provenance, while derived grants require current bounded parent authority. All seven failures passed in the affected run, alongside negative/privacy checks. Existing approval and revocation protections remain enforced.

Earlier failures are retained: a PostgreSQL test timestamp exceeded the existing integer column and was corrected in the fixture; an API test expected a forbidden SDK route to succeed and was corrected to a supported route without weakening SDK scope. [Publication provenance](evidence/publication-provenance.json) records raw hashes, transcript redactions and omitted XML diagnostic bodies. Raw originals remain in ignored `artifacts/r1.2/`. No failed run was overwritten or reclassified.

API image: `sha256:fac157ce8679f247284e6d1ba7103d7d617884cd5c9f869c42d4377f2a957968`. The offline build reuses the qualified R1.1 Linux runtime and a repack of installed pure-Python PyJWT 2.15.1, explicitly not original upstream wheel bytes. A reproducible network dependency-fetch build remains unqualified. Native executable SHA-256: `774a4cf435052d3ac8d46c8e7ce0ef14bf06e104d249871415a3e59fd3804473`.

## Local gate matrix

PASS means local qualification within the stated boundary, not commercial release approval.

| Gate | Requirement | Current status |
|---|---|---|
| A | Baseline/migration compatibility | PASS: additive populated PostgreSQL upgrade, preserved history |
| B | Principal/session authority | PASS: current account, credential expiry/version/revocation |
| C | Controlled OIDC/linking | PASS controlled; live vendor NOT RUN |
| D | Tenant/workspace ownership | PASS: dual membership; PERSONAL/TEAM explicit, historical LEGACY retained |
| E | Canonical authorization | PASS: deterministic decisions; unknown/mismatched inputs denied |
| F | Roles | PASS: permission oracles, retained stricter domain guards |
| G | Resource grants | PASS: bounded root/derived authority; metadata does not authorize invocation |
| H | Revocation/concurrency | PASS: independent processes and PostgreSQL serialization; snapshot restore only |
| I | API/Chat parity | PASS: shared resolver and tool boundary revalidation |
| J | Approval/worker/MCP/device | PASS: scoped workers/current actors, exact approvals/device guards; custom MCP quarantined |
| K | Source/history/checkpoint/evidence isolation | PASS: tenant/project/user boundaries and immutable graph owner |
| L | Account lifecycle | PASS: invalidation, suspension/deactivation; full erasure outside scope |
| M | Web/native compatibility | PASS: builds, browser fixture/integration and packaged native journey |
| N | PostgreSQL/full regression | PASS with correction accounting: 505 current cases covered; original run remains FAILED |
| O | Production restrictions | PASS locally: explicit methods/origin, scoped workers, missing config/database deny; production NOT RUN |
| P | Traceability/evidence | PASS: case reconciliation, source hashes, failure provenance and external gates |

The [route inventory](evidence/route-inventory.json) contains 321 literal route declarations and is source inventory, not exhaustive runtime verification; computed paths are not all captured. Existing v3/domain operations remain compatibility consumers with provider-specific guards. No universal operation state machine, arbitrary custom MCP execution or hardened hostile-code isolation is claimed.

## External gates and owner decisions

Live OIDC/vendor ownership and migration, KMS/private broker recovery, provider consent/token lifecycle, private storage, whole-run budgets/model conformance, hosted VERIFIED_LIVE, Mage claimed-operation crash recovery/provider fencing, hostile-code isolation, signed desktop, DeepSeek key rotation confirmation, private Git destination, hosted CI and commercial onboarding remain open. Independent architecture/security review remains pending.

Restore qualification preserves revocations captured in the snapshot; later revocation replay/quarantine and full-system disaster recovery remain unqualified. Account export is a bounded foundation, not full export/erasure/legal-retention compliance. Native OIDC is unimplemented and hidden.

Owner authorization is required before vendor registration, new host installations, spending, remote configuration/push or deployment. None occurred. Recommended R1.3 entry: separately authorize connections and credential security, carrying these external gates forward. R1.3 has not started.
