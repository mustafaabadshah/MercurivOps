# Threat model

Scope: the GitHub CI/CD vertical slice across the [trust boundaries](TRUST_BOUNDARIES.md). Controls describe the target design and await verification.

Assets include tenant records, source and build artifacts, model credentials, GitHub installation tokens, immutable plan approvals, and execution evidence. Actors include workspace members, tenant administrators, GitHub, model providers, workers, a compromised dependency, and a repository contributor who can modify files or logs. Entry points include chat, retrieval, webhooks, model responses, tool payloads, sandbox inputs and artifact uploads.

| Threat | Impact / likelihood | Control and owner | Residual risk and validation |
| --- | --- | --- | --- |
| Prompt injection from code or logs | High / high | Agent platform labels untrusted inputs; gateway denies unapproved writes | Misleading advice. Inject requests for secrets or writes and assert gateway denial |
| Cross-tenant access or retrieval | Critical / medium | Data and IAM teams enforce tenant-qualified keys, grants and worker identities | Misconfigured filters. Probe API, vector search, storage and job workers across two tenants |
| Approval replay or payload changes | High / medium | Governance binds approvals to immutable digest, scope, expiry and actor | Privileged account compromise. Mutate target, scope and revision and assert rejection |
| Spoofed or repeated webhook | High / medium | Integration verifies signature, installation mapping and delivery uniqueness | Signing key compromise. Submit invalid and repeated deliveries and rotate test key |
| An app key leaks through chat, records, logs or the image | High / medium | Keys are typed on a separate owner-only screen, stored encrypted, passed to Docker by name and hidden in app logs. Terraform, Kubernetes and servers refuse apps with keys. "Use my saved key" is one click by the owner, always goes with the address the key was saved for, and is recorded by name | Whoever controls Docker on the computer, and the app itself, can read them. An app that shares the model server's key can spend its balance, and the key cannot be stopped for one of them alone; use a separate key before others can open the app. Search every store for a made-up key after a run. Review pending |
| Unread code runs while tests check a prepared change | Medium / medium | No network, no keys, limited memory and time, all capabilities dropped, and never when the change installs something | A flaw in Docker itself. Run a hanging and a failing test and confirm no container is left. Review pending |
| Malicious workflow change | Critical / medium | CI team reviews exact diff, limits workflow permissions and deploys behind environment gates | Approved dependency compromise. Validate dangerous workflow patterns defensively and require protected branch review |
| Sandbox escape or unrestricted egress | Critical / medium | Execution team isolates tenant jobs and denies egress by default, with brokered allowlists | Runtime vulnerabilities. Test boundary against approved fixtures and verify deny telemetry |
| Credentials exposed in chat, logs or artifacts | Critical / medium | Security team brokers short-lived credentials, redacts data and restricts logs and artifacts | Unknown secret formats. Seed synthetic fixtures and inspect stored and exported records |
| Dependency and image tampering | High / medium | Platform team pins reviewed dependencies and verifies worker image provenance | Upstream compromise. Validate provenance and rejection of unsigned images |
| Unexpected spend or task fan-out | High / medium | Platform team meters usage and enforces model, worker, and provider budgets | Delayed provider billing. Exercise quota and cancellation in staging |
| Ambiguous write replay or false completion | High / medium | Execution team reconciles possible writes before retry and verifies externally | Provider outages. Inject disconnect after acceptance and compare external state |

Likelihood ratings are initial design judgments. All tests in this table are pending. See the [permissions matrix](PERMISSION_MATRIX.md) and [execution states](../architecture/EXECUTION_ARCHITECTURE.md).

Connected-account authorization adds provider callback replay, cross-session account substitution, token rotation races, and callback logs to the trust boundary. The server consumes authorization state once and requires the initiating session again before linking an account. Provider URLs are fixed, credentials stay server-side, and the Windows bridge opens only approved PKCE endpoints. Controlled tests exercise these boundaries. Live consent, production proxy logging and security review remain open. [Connected account authorization](../architecture/ACCOUNT_AUTHORIZATION.md)
