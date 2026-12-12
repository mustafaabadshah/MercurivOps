# Principal and session authority

User remains the stable internal identity. Opaque Session and ApiToken records remain credential authorities. Principal distinguishes human web/native sessions, scoped API credentials, operator workers and enrolled devices. Principal carries no raw credential or provider token. Every workspace decision resolves current User, Member and OrganizationMember state from PostgreSQL; session tokens contain no role grants.

```mermaid
stateDiagram-v2
 [*] --> Unauthenticated
 Unauthenticated --> Active: password or verified OIDC code exchange
 Active --> Reauthentication: expiry, logout or credential invalidation
 Active --> Restricted: membership or grant revoked
 Active --> Suspended: account lifecycle change
 Reauthentication --> Active: new permitted sign-in
 Suspended --> Review: controlled recovery required
```

Session method, creation time and account authentication version are durable. Sensitive linking, unlinking, password and account changes require recent authentication. Password changes and unlinking invalidate sessions/API credentials and device sessions. Legacy sessions with a recognized email/GitHub identity retain that method; unknown historical methods require fresh sign-in. Existing user IDs are preserved.

Cookie mutations require the exact web Origin. Native/API bearer paths remain distinct and reject conflicting identities. Production cookies are Secure/HttpOnly/SameSite=Lax. No bearer is stored in localStorage; the native adapter clears its in-memory bearer on rejection. Production does not silently fall back to password/GitHub login.
