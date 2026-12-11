# MercurivOps M40.6.1 execution report

**Verdict** — `M40_6_1_UNIVERSAL_SDK_READ_AND_MUTATION_LOCAL_VERIFIED`. M40.7 can begin. M41 remains closed until final acceptance.

## Repository baseline

The workspace is a valid Git worktree with an unborn `master` branch. HEAD does not resolve and the index has no tracked files. The internal capture refs inspected resolve to a tree. No repository metadata was changed. The [source baseline](../../artifacts/m40_6_1/baseline.json) records SHA-256 hashes. HEAD-based diffs and commit-backed worktrees remain unavailable. Any recovery should begin by identifying a verified historical repository separately and requires authorization before changing refs or creating commits.

## Credential provisioning and health

The reviewed project SDK now accepts platform-managed references bound to a workspace, provider, connector, project, and read permission. The existing encrypted key store holds the value. Configuration, model context, receipts, and audit entries carry no plaintext. The manifest-proof fixture performs a real keyed check with a synthetic credential. Its tested lifecycle includes wrong references, an invalid proof, rotation, restart persistence, and revocation.

Health checks are explicit reads cached for 30 seconds, or 60 seconds for a rate limit. They distinguish GitHub grant response, stored Knowledge access, fresh Local Agent heartbeat, current Project Manifest snapshot, and a verified credential-backed proof. GitHub health covers a bounded first grant page and reports unavailable when that page cannot establish presence. The Connections screen displays observed health and approval requirements. Health does not authorize an invocation.

## SDK mutation

The scripted Deep Agents runtime discovered the Local Agent patch with `REQUIRES_APPROVAL`, inspected its schema, and submitted the typed proposal. Read-only mode blocked proposal. The SDK binds the connector instance, operation schema, execution mode, and exact patch to the existing M40.5 digest. Only the established owner approval endpoint can queue a pending operation. The Local Agent still applies and verifies it through the existing worker channel.

The trusted fixture stayed unchanged before approval, and the original source stayed unchanged after the patch. The SDK returned the recorded verified outcome. Matching retries reused the operation, and changed arguments were rejected. The existing reconciliation path retains evidence for work already dispatched when revocation or a lost worker response occurs.

## Boundaries

Credential-backed provisioning covers reviewed adapters using scoped workspace-stored credentials. Existing OAuth, device and directory-grant integrations retain their provider-specific authorization. Hosted-model and live GitHub checks and PostgreSQL are separate from the fixture evidence. No new commercial or internship live use cases are claimed.

## Verification

The full backend regression passed 125 tests and skipped PostgreSQL because its integration URL was unavailable. It included the real patch in a separate Local Agent process and recovery of a lost SDK result after an actual effect and grant revocation. Ruff and dependency checks passed. The final run used controlled project and DNS fixtures for two tests whose setup had depended on public DNS.

TypeScript, the production build, and the prototype JavaScript syntax check passed. Three fixture and two FastAPI Edge tests passed. The browser exercised the new health control through FastAPI.

The scripted mutation scenario produced a 606-byte discovery response for two offers. Individual measurement fixtures produced 319 bytes for manifest read discovery, 309 bytes for a credential-backed offer, and 36 bytes for a revoked offer. Hosted token usage was not measured.

See the [Git state](../../artifacts/m40_6_1/git_state.json), [SDK patch diff](../../artifacts/m40_6_1/sdk_patch.json), [Deep Agents mutation evidence](../../artifacts/m40_6_1/agent_patch.json), [credential health evidence](../../artifacts/m40_6_1/credential_health.json), and [consolidated verification](../../artifacts/m40_6_1/evidence.json).
