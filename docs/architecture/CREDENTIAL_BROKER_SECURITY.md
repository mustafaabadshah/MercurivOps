# Credential Broker Security (v3.1)

`UniversalCredentialBroker` (`foundation/v3/connection_broker.py`):
- Reuses `foundation.local_vault.windows_local_key` / Fernet encryption at rest.
- Binds AAD metadata (`sha256(workspace_id:owner_id:connection_id:provider_id)`) inside encrypted payloads to prevent cross-tenant ciphertext or reference substitution.
- Supports `store_secret`, `rotate_secret`, `revoke_secret`, and `resolve_for_execution` (returning `(CredentialHandle, secret)` only to trusted adapters, never to models or frontend responses).
- OAuth/external callbacks (`create_oauth_setup_tx`, `verify_oauth_callback`) enforce CSRF state + PKCE verifier + single-use consumption + tenant binding.
