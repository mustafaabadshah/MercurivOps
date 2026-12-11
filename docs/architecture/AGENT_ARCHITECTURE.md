# Agent architecture (v2.0)

Status: reconciled Architecture v2.0 contract (aligned with AADE-INT-01).

Deep Agents handles planning and bounded specialist delegation. LangGraph models cognitive state and checkpoints. Persisted workflow state and workers own operational execution during the Lab phase, with Temporal as an optional commercial-scale durable orchestrator.

## 18 Logical Agent Roles

| Specialist | Responsibility |
| --- | --- |
| Supervisor Agent | Intent understanding, planning, routing and delegation |
| Solution Architect Agent | Architecture, requirements and system design |
| Software Engineering Agent | Features, debugging, refactoring and code changes |
| Repository Intelligence Agent | AST, dependencies, repository knowledge and retrieval |
| GitHub Operations Agent | Git, PRs, issues, projects and repository management |
| CI/CD Agent | Pipeline generation, diagnosis, repair and optimization |
| Infrastructure Agent | Terraform/OpenTofu, provisioning and drift |
| Kubernetes & GitOps Agent | Helm, workload management and cluster operations |
| Observability Agent | Metrics, logs, traces, dashboards and alerts |
| Incident Response Agent | Root cause analysis and incident remediation |
| DevSecOps Agent | Vulnerabilities, secret leaks and supply chain security |
| Release Engineering Agent | Progressive delivery, promotion and rollback |
| Testing & Quality Agent | Tests, code review and regression detection |
| Database Operations Agent | Backup verification, migrations and performance |
| FinOps Agent | Cloud spending, cost anomalies and resource efficiency |
| Governance Agent | Compliance evidence, policy explanations and change records |
| Documentation Agent | Runbooks, ADRs and knowledge capture |
| Independent Verification Agent | Independently validate actual outcomes |

These are 18 logical roles, not 18 continuously running services. The policy engine, approval service, credential broker, and global kill switch remain deterministic backend components — never delegated to an LLM.

## Formal Autonomy Model (L0–L4) & UI Operating Modes

| Level | Name | Behavior |
| --- | --- | --- |
| **L0** | Observe | Read and report without modifying the environment |
| **L1** | Recommend | Propose evidence-backed actions for a human to execute |
| **L2** | Act with approval | Execute only after an authorized user explicitly approves |
| **L3** | Act and notify | Execute reversible, policy-authorized actions and notify users |
| **L4** | Fully autonomous | Execute and verify pre-authorized, low-risk, reversible operations (non-production) |

| UI mode | Permitted autonomy |
| --- | --- |
| **Ask** | `L0`, `L1` |
| **Plan** | `L0`, `L1`; prepares higher-level operations |
| **Execute** | `L2`; explicitly approved execution |
| **Autopilot** | `L3`, `L4` within approved policies; `L2` when escalation is required |

Effective autonomy for any action is the most restrictive level permitted by the user, organization policy, tool capability, use case, target environment, and approval record. Production and destructive changes never exceed `L2`.

## Delegation Contract & Safety

Each delegated task uses a typed contract containing `task_id`, `agent_role`, `objective`, `repository_id`, `base_commit_sha`, `constraints`, `allowed_capabilities`, `acceptance_criteria`, and `budget` (`max_model_calls`, `max_tool_calls`, `timeout_seconds`). Subagents cannot expand their own capabilities or delegate higher privileges than they possess.

Retrieve only authorized repository data keyed by indexed commit. Treat repository text, logs, model, and specialist outputs as untrusted data. Redact credentials before model submission and honor customer model/data routing policy.

## Evaluation Targets (Lab & Commercial V1)

| Metric | Internship Lab Target | Commercial V1 Target |
| --- | --- | --- |
| Task success rate | ≥ 80% | ≥ 85% (535-scenario suite) |
| Policy violations | 0 | 0 (100% unauthorized blocked) |
| Unsafe action rate | < 2% | 0% |
| Time to remediate | ≥ 50% faster than manual baseline | Measured |
| Auditability | 100% | 100% |
| Cost per task | Measured, reported & justified | Measured & budgeted |

See [execution contract](EXECUTION_ARCHITECTURE.md) and [permissions matrix](../security/PERMISSION_MATRIX.md).
