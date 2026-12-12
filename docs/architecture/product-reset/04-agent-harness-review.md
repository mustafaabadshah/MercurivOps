# Agent harness assessment

The model can choose tools and multiple investigation steps in the Deep Agents graph. Existing scripted fixtures demonstrate contracts, not general intelligence. Ordinary general chat may instead use `models.stream_model`; repository/project requests or explicit plan/execute modes enter the graph. `/agent/run` and `/agent/resume` provide another API surface. The system is partially agent-native, with divergent entry policies rather than an absent harness.

| Responsibility | Existing behavior | Assessment |
|---|---|---|
| Construction/strategy | create_deep_agent, five application specialists by default; custom adaptive profile exists but primary app calls do not select it | Retain harness; establish one explicit runtime configuration |
| Planning/delegation | Native tool loop and subagent machinery plus application prompt/profile rules | Optional strategy, not mandatory collaboration; framework general-purpose subagent is separate |
| Context | Indexed commit/source snapshots, structured project context, retained conversation/checkpoints | Retain isolation; measure prompt grounding and long-context behavior |
| Filesystem/skills | SDK backend/skills support installed; application passes deny read/write for `/**`, no skills paths/backend supplied | Deliberate containment, but no useful agent filesystem/skills experience yet; mount trusted read-only guidance separately from untrusted source |
| Memory | Bounded non-authoritative working-memory tools and persistence; immutable graph owner | Preserve scope; do not duplicate summarization already supplied by framework middleware |
| Research | Bounded official docs/package/release tools and safe-fetch controls | Reusable tools; source freshness and actual model use unmeasured |
| Discovery | Compact registry and connector discovery exist alongside 59 always supplied schemas | Discovery does not yet replace broad schema injection |
| Limits/recovery | Per-call retry guard, shared in-turn counts, coordinated checkpoint resume | Real useful custom governance; whole-run reservation and provider outcome fencing still open |
| Streaming/cancellation | Graph synchronous invoke; recorded events emitted later. Browser aborts transport; no complete server-side cancellation contract established | Distinguish transport stop from acknowledged provider/operation cancellation |
| Verification | Deterministic validators and independent provider read evidence exist; a verifier subagent is only a reasoning role | Require observed checks for every success claim; do not equate role name with independent identity |

Measured baseline: **59 application tools, 18,370 serialized schema bytes** in an empty scope, excluding framework tools, provider additions and prompt/messages. This is not a token count or the exact provider request. No paid-model latency or accuracy comparison was run. [Measurement](evidence/source-measurements.json).

```mermaid
flowchart LR
 User[Existing request] --> Route[Direct or graph route]
 Route --> Scope[Current authorized context]
 Scope --> Model[Maintained model/tool loop]
 Model --> Discover[Proposed relevant schemas and skills]
 Discover --> Gateway[Existing deterministic tool authority]
 Gateway --> Result[Actual result / evidence / blocked state]
 Result --> Model
 Model --> Pause[Exact approval interrupt when required]
 Pause --> Resume[Recheck identity, grants and run budget]
 Resume --> Model
```

Retain deterministic constraints and useful engines, not mandatory generic sequencing. Disposition:

| Existing family | Preferred representation |
|---|---|
| Requirements extraction and architecture recommendations | Reusable guidance + structured draft tools; optional workflow |
| Pipeline enumeration/synthesis | Artifact-generation tools; retain DAG and policy validators |
| Compatibility and security checks | Deterministic validation tools, not unconstrained model opinion |
| Pricing/cost estimation | Deterministic Decimal calculations with timestamped source; never replace with guessed prices |
| Comparative explorer | Optional evidence-backed comparison tool; remove compulsory prerequisites where not needed |
| M49 recommendation / M61 operational composition | Optional reproducible workflows for explicit objectives, not default chat strategy |
| Repository intelligence, hybrid search, research | Read-only tools with source provenance |
| GitHub/GitLab/Jenkins/Azure DevOps changes; container/SSH/IaC/Ansible/install; cloud/Kubernetes/Helm/GitOps/Mage/local deployment | Governed operation adapters preserving individual resource/approval/reconciliation semantics |
| Legacy role dispatcher and milestone handoff wrappers | Investigate actual callers; compatibility facades pending consumer migration, not immediate deletion |

[Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview) already supplies a maintained harness. Its [skills](https://docs.langchain.com/oss/python/deepagents/skills) and [backends](https://docs.langchain.com/oss/python/deepagents/backends) offer adoption paths. Current documentation may exceed installed 0.7.44; installed signatures/source were checked and no upgrade is implied. Benchmark adaptive configuration before replacing the runtime; see [evaluation strategy](09-agent-evaluation-strategy.md).
