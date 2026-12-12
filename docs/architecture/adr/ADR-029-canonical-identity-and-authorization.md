# ADR-029 — Canonical identity and current authorization

Status: implemented and locally qualified in R1.2; independent external security/architecture review pending.

Reuse User, Session, Organization, Workspace and existing grants. Resolve opaque credentials into a credential-free Principal. Make deterministic current-state decisions independent of the LLM; maintain provider-specific approval/resource guards. Use the installed maintained PyJWT verifier for configured OIDC code/PKCE. Identify external accounts by issuer+subject, never email alone. Do not select a vendor or introduce a new tenant table/service.

Additive r12_001 preserves account IDs, memberships, checkpoints and receipts. Unknown historical session/memory ownership is not invented. Preserve the shared web/native product; unqualified flows stay unavailable. Native OIDC, managed keys, budgets, operation fencing and commercial deployment retain separate gates.

[R1.2 evidence and boundaries](../r1.2/07-verification-and-open-gates.md)
