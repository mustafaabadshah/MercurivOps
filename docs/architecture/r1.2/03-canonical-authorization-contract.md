# Canonical authorization contract

foundation/authorization.py is the deterministic decision boundary. Input is an authenticated Principal plus workspace, action, resource type/ID and optional project. Unknown actions/principal kinds/resources, mismatched scope and inactive accounts/memberships deny. Output is ALLOW/DENY, stable reason, validated tenant/workspace/role, evidence references, restrictions and correlation ID. No permission cache or LLM-derived role is consulted.

```mermaid
flowchart LR
 Credential --> Principal[Current platform credential]
 Principal --> Tenant[Account and both memberships]
 Tenant --> Resource[Owner and resource relationships]
 Resource --> Grant[Current bounded grant and parent]
 Grant --> Policy[Provider policy and exact approval]
 Policy --> Worker[Scoped worker or device]
 Worker --> Evidence[Independent outcome evidence]
```

API auth, membership helpers, resource grant consumers and Mage workers use compatibility adapters into this contract. Provider-specific resource identity, approval digests, expiry and verification checks remain mandatory. Authorization never substitutes for exact approval.

Agent tool closures carry server-selected authority. Every invocation rechecks credential, membership, resource scope and captured role, including after tool return. Revocation cannot be undone by checkpoints, memory, tool descriptions or subagents. Current graph ownership/generation guards remain in place.
