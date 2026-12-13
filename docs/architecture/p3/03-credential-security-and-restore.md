# Credential security and restore boundaries

Production credential use is blocked. UniversalCredentialBroker explicitly refuses local file/memory credentials in production persistence mode, including store, resolution, rotation, version lookup and revocation. Its security status does not claim managed key protection or production readiness. No environment switch qualifies the local implementation as managed KMS.

The local encrypted broker is for controlled qualification. Its existing OS file lock serializes independent processes. Records bind tenant/workspace, owner, connection, provider, version, purpose and optional expiry into authenticated ciphertext. References use random UUIDs; ephemeral brokers use random Fernet keys. Rotation is compare-and-set. Temporary OAuth handoffs are revoked durably before returning their plaintext and cannot be resolved as ordinary execution credentials.

Local evidence checks replay after database-only restoration, rejected stale versions, authenticated expiry metadata, actual expiry, cross-owner substitution, independent-process single-use consumption, cancelled in-flight callbacks and revoked credentials. Original broker compatibility tests remain part of the affected regression.

These controls do **not** protect against restoring the database, broker records and key together to an earlier snapshot. They do not qualify crash-durable storage, a separate managed broker service identity, external revocation reconciliation, managed key recovery or full disaster recovery. Restored/reconciled production credentials must remain quarantined until those gates are implemented and independently verified. Real credentials must not be supplied to this local test backend.

Continuation: an actual PostgreSQL test runs two independent refresh workers against the shared broker, observes the second writer waiting on a database lock, then verifies a single provider exchange, committed version 2 and rejection of stale version 1. This is narrow local concurrency evidence, not production credential recovery.

Remaining work includes explicit restore-generation quarantine/reconciliation, managed storage/key lifecycle, invalid-grant and revoke-during-refresh PostgreSQL negatives, complete token-expiry/reconnect UX and qualification of legacy credential consumers. Security and architecture review remain pending.
