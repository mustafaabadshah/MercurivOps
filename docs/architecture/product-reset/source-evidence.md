# Source anchors

Paths and line anchors refer to baseline 2c5f07f. P0 preserved their bytes; see [integrity](evidence/source-integrity.json). A line anchor establishes inspected implementation, not execution coverage.

| Area | Source anchor / inspected responsibility |
|---|---|
| Chat routing | [app.py](../../../foundation/app.py#L1877): owned conversation/current context; L1993 model resolution; L2094 runtime predicate; L2163 post-invoke events |
| Agent run/resume | [app.py](../../../foundation/app.py#L2289) and [runtime.py](../../../foundation/agent_runtime/runtime.py#L191): coordinated invocation, L265 resume |
| Harness construction | [runtime.py](../../../foundation/agent_runtime/runtime.py#L97): compile, all tool values, optional profile, default specialists, deny filesystem permissions |
| Tool availability | [tool_adapter.py](../../../foundation/agent_runtime/tool_adapter.py#L1660): registry return path and authority wrapper; exact definitions in measurement JSON |
| Profiles/memory | [adaptive_harness.py](../../../foundation/agent_runtime/adaptive_harness.py#L39): selector and bounded non-authoritative memory |
| Model transports | [model_adapter.py](../../../foundation/agent_runtime/model_adapter.py#L85) versus [models.py](../../../foundation/models.py#L309) |
| Turn limits | [turn_budget.py](../../../foundation/agent_runtime/turn_budget.py#L16): local counters, deadlines and retry debit |
| Identity/tenant | [identity.py](../../../foundation/identity.py#L26), [authorization.py](../../../foundation/authorization.py#L83), [identity_routes.py](../../../foundation/identity_routes.py#L304) |
| Credential storage | [connection_broker.py](../../../foundation/v3/connection_broker.py#L160): configured store and production containment |
| Mage crash window | [mage_worker.py](../../../foundation/v3/mage_worker.py#L130): scan and committed claim; historical R0.1 reproduction retained |
| Worker scope | [worker_authority.py](../../../foundation/worker_authority.py#L38) and [cloud_worker.py](../../../services/cloud_worker.py#L110) |
| Connection concepts | [connector_contract.py](../../../foundation/v3/connector_contract.py), [capability_registry.py](../../../foundation/v3/capability_registry.py), [account_routes.py](../../../foundation/account_routes.py) |
| Optional engineering workflow | [recommendation_workflow.py](../../../foundation/v3/recommendation_workflow.py#L44), [operational_workflow.py](../../../foundation/v3/operational_workflow.py#L88) |
| Local execution | [local_agent.py](../../../foundation/v3/local_agent.py#L19), [execution_workspace.py](../../../foundation/v3/execution_workspace.py#L60), [sandbox.py](../../../foundation/sandbox.py) |
| Navigation/context | [workspace-shell.tsx](../../../apps/web/components/workspace/workspace-shell.tsx#L8), [workspace-app.tsx](../../../apps/web/components/workspace/workspace-app.tsx#L60), [projects-view.tsx](../../../apps/web/components/workspace/projects-view.tsx#L62) |
| Connection UX | [workspace-views.tsx](../../../apps/web/components/workspace/workspace-views.tsx#L96), [account-authorization.tsx](../../../apps/web/components/workspace/account-authorization.tsx#L89) |
| Composer/reviews | [chat-view.tsx](../../../apps/web/components/workspace/chat-view.tsx#L185), [approval-review.tsx](../../../apps/web/components/workspace/approval-review.tsx#L13), [use-conversation.ts](../../../apps/web/components/workspace/use-conversation.ts#L241) |
| Shared native entry | [main.tsx](../../../apps/desktop/src/main.tsx), [native-auth.ts](../../../apps/desktop/src/native-auth.ts), [tauri.conf.json](../../../apps/desktop/src-tauri/tauri.conf.json) |
| Evaluation/build | [evals.py](../../../foundation/evals.py#L17), [Dockerfile.api](../../../Dockerfile.api), [CI](../../../.github/workflows/m32-integration.yml), [phase1 CI](../../../.github/workflows/phase1.yml) |

Existing framework installed source was also inspected: `deepagents/graph.py` supports skills/backends and automatically assembles filesystem, subagent and other middleware. General-purpose subagent defaults are distinct from MercurivOps' five specialist definitions. Supplying an empty specialist list alone must not be interpreted as disabling framework delegation.
