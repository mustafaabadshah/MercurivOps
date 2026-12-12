# R1.2 identity, tenancy and authorization

Verdict: `R1_2_IDENTITY_TENANCY_AUTHORIZATION_LOCAL_VERIFIED_EXTERNAL_GATES_OPEN`.

Local qualification completed from clean codex/product-recovery at 46b373f6970ae5024dd7ff7e445c766892ce3b74. Implementation commit: 6e08d5c989473a5c2f9812998b47776c255adf3e. R1.1 remains accepted locally. This milestone consolidates current account/session, organization/workspace and resource-grant decisions without replacing Deep Agents or the shared workspace.

New code is in foundation/identity.py, authorization.py, oidc.py, identity_routes.py and worker_authority.py. Production requires explicit allowed sign-in methods and an HTTPS web origin. OIDC is configured by the operator; no commercial vendor or live provider registration was selected. External security and architecture review remain pending.

All 505 current backend cases have executed passing evidence, combining unchanged full-run passes, a 46-case correction and one restore delta. The original full run remains recorded as failed. Web checks/build, 11 fixture tests, 32 integrated tests, the packaged native journey and the offline local API image passed. The normal dependency-download image build failed; it is not reclassified as successful.

The final report is [07](07-verification-and-open-gates.md). R1.3 requires separate authorization and has not started.
