# Resource grants and revocation

SelfServiceConnectionRecord and ResourceGrantRecord remain authoritative. Their stored structured views must agree with their relational scope and current state. Account owner and acting member must both remain authorized. Only connected accounts execute. Claimed caller roles are ignored in favor of current membership.

Personal credentials are private. An owner-issued root grant requires explicit issuer provenance and actor/resource/operation scope, backed by the current connection owner. Grants derived from another grant additionally require their current owner source grant. Delegation cannot widen operations or project scope, use another provider, continue after parent revocation/expiry, or delegate again. Sharing expiry is bounded by the source. Discovery is derived visibility; invocation revalidates independently.

Revocation applies at the next discovery, read, proposal, approval, enqueue, worker or device boundary. Existing effects cannot be reversed by local revocation. Historical receipts remain retained. Provider race fencing and Mage claimed-operation crash recovery remain R1.5.

Legacy SSH routes are explicitly owner-bound; another workspace administrator cannot read, use or revoke a personal SSH connection. Production legacy environment-credential fallback is unavailable without an authorized canonical account connection. Live token/broker lifecycle remains R1.3.

Explicit PROJECT ownership publishes sanitized connection metadata to project members. Metadata visibility does not authorize capability invocation or credential resolution. Personal account metadata remains private. This preserves existing product behavior while keeping invocation grants separate.

Actual PostgreSQL backup/restore preserves the revocations present in the captured snapshot and denies the interrupted run afterward. Revocations occurring after that snapshot require a replay or quarantine policy; this test does not qualify full-system disaster recovery.
