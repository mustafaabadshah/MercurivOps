# P3-L owner checklist — blocked

Do not enter real credentials, register an App for this execution, authorize genuine consent or make live model/provider calls under the current local authorization. A separate explicit P3-L instruction and qualified credential infrastructure are required.

1. Close P3 implementation gaps and its local PostgreSQL, web and packaged native gates. Review current architecture/security evidence independently.
2. Qualify a private managed credential backend, managed encryption keys, workload identity, least-privilege broker access, durable refresh/rotation, audit retention, revocation and restore-generation quarantine. The current local backend deliberately reports production unavailable; configuring a local vault directory cannot satisfy this prerequisite.
3. After separate owner authorization, register a staging GitHub App with repository metadata, contents, pull requests, Actions and Checks read permissions only. No write permission or installation signer is needed for this chosen user-token reference read path. Install it on only the synthetic/staging repositories needed for the test. Do not use private customer repositories.
4. Register the exact callback `<MERCURIVOPS_PUBLIC_API>/api/v1/account-authorization/github/callback`. Use an owner-approved HTTPS public API origin and matching web origin; HTTPS is required outside permitted loopback development. Review OAuth PKCE and expiring user access token settings, and distinguish App ID from client ID. No broad wildcard callback.
5. Provision `GITHUB_APP_ID`, `GITHUB_APP_CLIENT_ID`, `GITHUB_APP_CLIENT_SECRET`, `MERCURIVOPS_PUBLIC_API` and `MERCURIVOPS_WEB_ORIGIN` only through the qualified secret/configuration mechanism. Configure approved application encryption and production persistence settings through that mechanism; do not paste values into Chat, Git, model context or artifacts. The provider-independent production credential contract is now implemented in `foundation/v3/production_credentials.py` (`ProductionCredentialConfig`, `ManagedEnvelopeBrokerBackend`), requiring:
   - `MERCURIVOPS_CREDENTIAL_BACKEND=managed_envelope_v1`
   - `MERCURIVOPS_KMS_KEY_ID` (managed KMS key ARN/URI/ID)
   - `MERCURIVOPS_WORKLOAD_IDENTITY` (workload OIDC/IAM/SPIFFE principal; never static infrastructure keys)
   - `MERCURIVOPS_RECOVERY_AUTHORITY_URL` (`https://...` external recovery-generation authority independent of the SQL database)
   - `MERCURIVOPS_CREDENTIAL_STORE_MODE` (`private_db_envelope` or `managed_secret_service`)
   - Concrete cloud KMS/secret-service adapters and deployed recovery authority still require owner cloud selection and provisioning before P3-L is executable.
6. Use a synthetic staging repository with a known benign commit, a controlled failing CI run and independently known expected evidence. Test identity binding, installation/App intersection, explicit immutable resource selection, read access, bounded log handling, refresh, provider removal, local/source/share revocation and restore restrictions. The continuation implements controlled logs/investigation; actual download hosts, Checks read permission and live token behavior still require separate qualification. Unknown log hosts and compressed downloads are denied.
7. Confirm that a delegated user can read only the selected repository, cannot browse the owner's account or resolve credentials, and loses access when the owner source grant or membership is revoked. Verify current authority again on resume.
8. Record genuine live results separately from controlled fixture evidence. Revoke staging authorization and temporary grants, verify denial, and preserve sanitized evidence. Real-model spending, writes, deployments and P4 require separate authorization.

This checklist establishes prerequisites, not live acceptance or a claim that managed infrastructure has been delivered. Previously exposed DeepSeek key rotation is still unconfirmed; no key values are requested here.
