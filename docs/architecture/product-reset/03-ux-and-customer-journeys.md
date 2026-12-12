# Actual UX and proposed interactions

The current light theme is restrained and coherent: quiet rail, clear composer, limited decoration, user logo, useful empty space. Another cosmetic redesign is not the priority. Fresh-user behavior was exercised against the real app/API with synthetic SQLite in test mode, not mocked provider responses. [Observed journey](evidence/ux-observations.json), [home](evidence/fresh-home.png), [directory](evidence/connector-discovery.png), [dark settings](evidence/settings-dark.png), [mobile](evidence/mobile-home.png).

Six automated clicks/field entries reach chat, including mandatory workspace naming; eight reach the first local-evidence response. These are automation observations, not human usability timings or time to a useful AI result. A general question works without a project. Reload preserves the conversation. At 390×844, document width remained 390 and the composer was visible. First Tab reaches the skip link. Theme survives reload. Clearing the synthetic session returns to sign-in. Real consent, repository import and meaningful model output were not executed.

| Screen/journey and actual route | Component / backend | Observation and impact | Severity / disposition / verification |
|---|---|---|---|
| Sign in `/` | SignIn; auth/methods, register/login | Functional consistent local forms; no password-recovery UI; native external sign-in unavailable | Medium SIMPLIFY; verify provider recovery/linking separately |
| First workspace `/` | FirstWorkspace; POST workspaces | Workspace name mandatory before any question | Low SIMPLIFY; opt-in naming/default personal workspace, preserve tenant creation transaction |
| Home/chat `/` | ChatView; POST chat | No visible model-readiness badge; local response offers repository connection even for general question | High SIMPLIFY; readiness→setup→retry original question without duplicate turn |
| Search `?view=history` | ConversationHistory; conversation APIs | Dedicated search/history exists; returning-user reload works | RETAIN; permission-aware search and long-history checks retained |
| Projects `?view=repositories` | ProjectsView/ProjectContext; projects and GitHub/repositories | Empty page offers repository URL, not general context-project creation; chat-created projects are explained | Medium SIMPLIFY; context project plus optional import/local attachment |
| Discover `?view=integrations` | ConnectionsView; connector catalog/account auth | 18 cards, five Planned. Initials rather than official logos; availability details behind selection | Medium HIDE planned by default; test supported/blocked/reconnect states |
| Connected `?view=connectors` | ConnectionsView/SelfServiceConnections; connections/v31 and instances | Account-first flows coexist with project instances and technical advanced configuration | Medium SIMPLIFY; account→resources→association, current grants retained |
| Cloud setup same connector screen | Provider panels; provider-specific APIs | Requires project even before infrastructure connection setup | Medium CONTEXTUALIZE; defer cloud onboarding until needed, do not invent universal OAuth |
| Composer response options `/` | ChatView; mode/task and routing | Auto defaults exist; mode also controls mutation permission, so removing it is a security change | Medium SIMPLIFY; keep explicit execution permission distinct from reasoning strategy |
| Activity/proposals `/` | useConversation/ApprovalReview and operation panels | Inline actual proposals plus nonmodal review prompt; graph events arrive after graph completion | High REFACTOR events; one review presentation retaining exact backend approval bindings |
| Executions `?view=plans` | ExecutionsView; CI/Mage and receipts | Repository and Mage-specific project selectors; useful diagnostics hidden under workspace tools | CONTEXTUALIZE; unified activity/history plus provider inspection |
| Knowledge `?view=knowledge` | KnowledgePanel; knowledge APIs | Separate primary section exists; need for daily use unestablished | CONTEXTUALIZE in project/attachments, retain search capability |
| Automations `?view=operations` | OperationsPanel; rules APIs | Secondary workspace-tools destination, not primary rail | RETAIN advanced; no evidence to remove working rules |
| Settings `?view=settings` | SettingsView/ModelSettings; model/routes | Theme/workspace then collapsed models and administration; account lifecycle backend lacks complete UI | Medium SIMPLIFY and ADMIN_ONLY actions; role-aware UX parity |
| Desktop | Shared WorkspaceApp/native transport | Real shared implementation and approved browser opener; native OIDC/signing/update qualification absent | RETAIN compatibility; web-first pilot pending demonstrated local advantage |

No architecture/pipeline engine is a primary rail item today; they are already under advanced engineering. Do not repeat an obsolete claim that users must complete every engine before asking a question. Requirements/architecture/pipeline/cost/comparison remain optional tooling, though some internal workflow calls sequence them.

Proposed wireframe, **not implemented**:

```text
New chat      | What are you working on?
Search        | [Ask about your engineering work             ↑]
Projects      | Model unavailable · Set up a model
Connectors    | Add repository · Open local workspace
Recent        |
Account       | Later: grounded answer / sources / draft diff
```

```mermaid
flowchart LR
 Signup[Proposed permitted sign-in] --> Personal[Default personal workspace]
 Personal --> Objective[Ask an objective]
 Objective --> Ready{Model ready?}
 Ready -->|no| Setup[Explain real setup / explicitly choose evidence mode]
 Ready -->|yes| Context{External context needed?}
 Context -->|yes| Consent[Connect account and choose authorized resources]
 Context -->|no| Answer[Useful answer]
 Consent --> Grounded[Grounded investigation]
 Grounded --> Draft[Draft correction and validation evidence]
 Draft --> Review[Exact review before external effect]
```

Target ordinary navigation: New chat, Search, Projects, Connectors, Recent, Account. Knowledge becomes contextual; Executions/Automations remain reachable advanced destinations until actual usage justifies promotion. No supported functionality should disappear without a replacement route.

For an individual/startup developer, readiness and repository access are the first obstacles; DevOps/cloud users face extra project/provider configuration; ML users see Mage-specific setup; team administrators lack complete identity/membership surfaces; returning users benefit from retained context/history but need clear expired/revoked connection recovery. These are expert walkthrough implications, not results from recruited customers.

Accessibility is partially evaluated, not certified: keyboard entry, viewport and theme checks passed; comprehensive contrast, screen-reader behavior, long content, modal focus restoration, reduced motion and assistive-technology coverage remain open. The review notification is nonmodal (no aria-modal); do not call lack of a focus trap a confirmed modal failure. Source-derived focus/label concerns require targeted verification before correction.
