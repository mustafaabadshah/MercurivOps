# Account, connector and resource contract

Architecture v4.1 / ADR-030 and canonical R1.2 authorization remain authoritative. This increment adds no tables, migration head or second authorization engine.

| Concept | Existing authority / current implementation |
|---|---|
| Provider definition | Versioned connector registry; the new GitHub account read client is not yet registered for agent discovery |
| Connected account | SelfServiceConnectionRecord with immutable external_account_id in SelfServiceConnectionView |
| Consent attempt | Session/user/workspace/provider-bound AccountOAuthAttempt; only the initiating authenticated session may complete it |
| Protected credential | UniversalCredentialBroker; the database stores opaque references and expected credential versions |
| Selected repository | ResourceGrantRecord with resource `github-repository:<installation-id>:<repository-id>` |
| Operation grant | Canonical ResourceGrantView and foundation.authorization.authorize_grant; only `github.account.repository.read` in this increment |
| Delegation | Existing owner source grant and explicit derived grants; connecting or attaching a resource does not grant access to all workspace members |
| Project source | Existing ProjectSourceRecord; account-resource-to-project integration is still pending |

The server discovers installations from the verified user's current GitHub App authorization. Client-supplied installation/repository identifiers are selectors, never proof. Each file request rechecks current identity, the configured App, read-only installation permissions, repository membership, credential version and canonical resource authority. Current platform credentials and membership are checked at every HTTP boundary and response chunk. No provider token is returned to the browser or model.

Existing explicit per-user sharing works for the selected repository using the canonical share API. Its recipient can read that repository but cannot browse all account installations, select new repositories or manage the owner's credential. Removing a source grant invalidates derived reads. A subsequent explicit owner selection creates a new source grant; it does not reactivate an old source or its shares.

Continuation: explicit additional-account authorization now derives a stable connection identity from the verified immutable provider subject, while retaining the historical default key for compatibility. Existing matching identities reconnect to their existing records; adoption serializes on the workspace member row. The typed GitHub account capability now participates in progressive registry discovery and controlled CI investigation. Project/organization UX and qualification and contextual Chat association remain pending. No account-wide or automatic project sharing is claimed.
