# Integration and security matrix

| Entry point | Authority and retained guards |
|---|---|
| Web/native/API | Shared current principal resolver; expiry/version/revocation; SDK route scopes |
| Workspace/project/history/search | Current dual membership and resource relationships; private conversation ownership |
| Chat/run/resume | Same scope; tool invocation revalidation; immutable R1.1 checkpoint owner |
| Connections/shares | Owner management; current delegated grants and source authority |
| Cloud/Mage/CI reads | Canonical grant adapter plus provider identity/resource policy |
| Approval/enqueue | Current role/grant plus existing immutable approval digest and expiry |
| Background workers | Explicit production provider/workspace scope; actor and grant revalidation; existing typed claim |
| Local Agent | Current enrollment authorizer, device credential and directory/operation approval |
| Custom MCP | Owner-visible quarantine; project validation; reviewed gateway transport remains separate |
| Memory | New user-bound records; unknown historical ownership remains inaccessible through personal reads |
| Artifacts/receipts/audit/usage | Existing workspace/project-qualified reads, independent evidence retained |

Remaining domain operation implementations retain their independently tested v3 guards. They are compatibility consumers, not a replacement canonical operation state machine. Unqualified native OIDC, arbitrary custom MCP execution, production global-environment credential fallback and legacy GitHub platform sign-in remain unavailable. No universal connector or hardened hostile-code isolation claim is made.

Exact tests, uncovered paths and gate outcomes are recorded in report 07. Source inventory is distinct from runtime verification.
