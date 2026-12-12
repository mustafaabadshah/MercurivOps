# Account lifecycle and OIDC readiness

OIDC uses installed PyJWT 2.15.1/cryptography with fixed RS256 verification, trusted issuer/audience, bounded no-redirect discovery/JWKS, key selection, time claims, state, nonce, PKCE and authorized-party/token-hash binding. HTTPS endpoints are operator-configured; response_mode=form_post keeps authorization codes out of callback URLs. Callback state is atomically consumed across processes and tied to an HttpOnly/Secure browser cookie. Platform sign-in and engineering account OAuth use separate attempts and purposes.

ExternalIdentity uniquely maps issuer+subject to an internal user. Email does not link identities. Explicit linking requires a recent current web session and its continuing validity. Unlinking the final usable method is denied; successful unlink/password change invalidates credentials. Native OIDC is not introduced; native password authentication remains supported when explicitly allowed.

ACTIVE, SUSPENDED, DEACTIVATED and DELETION_REQUESTED states affect access. Account changes retain original records. Authenticated export covers account metadata and currently authorized personal conversation history, excluding credentials and external source caches. Complete exports, erasure jobs, backup expiry, legal retention and full-system recovery remain future release work. Recovery of a closed account requires controlled identity/ownership review; there is no public reactivation bypass.

Required production settings: MERCURIVOPS_AUTH_METHODS (explicit permitted methods), HTTPS MERCURIVOPS_WEB_ORIGIN, and for oidc: MERCURIVOPS_OIDC_ISSUER, MERCURIVOPS_OIDC_CLIENT_ID and MERCURIVOPS_OIDC_REDIRECT_URI; optional MERCURIVOPS_OIDC_CLIENT_SECRET and explicitly trusted MERCURIVOPS_OIDC_ALLOWED_ORIGINS. No vendor application has been registered. Controlled issuer success is not live onboarding.

Before an OIDC-only production rollout, legacy GitHub-only platform users need explicit trusted linking or a reviewed recovery process. Unknown historical session methods require fresh sign-in; email matching never assigns identity ownership. Confirm vendor ownership, redirect/cookie behavior and account recovery against the selected provider before opening access.

Protocol references: [OIDC Core](https://openid.net/specs/openid-connect-core-1_0.html#IDTokenValidation), [PyJWT validation](https://pyjwt.readthedocs.io/en/stable/api.html), [PKCE](https://www.rfc-editor.org/rfc/rfc7636).
