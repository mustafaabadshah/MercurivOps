# Provider Rate-Limit & Context Efficiency Strategy (M33)

## M40 runtime update

Retries now run at the individual model-call boundary. The OpenAI-compatible SDK is configured for zero internal retries. The supervisor and named specialists share an in-memory turn budget for model attempts, tool steps, delegations, backoff and a monotonic deadline for starting new work. Resume creates a new budget. The deadline does not interrupt an already running provider call or tool. Persisted remaining budgets, token and cost ceilings, and live duration validation remain pending.

The earlier 15-second figure covered retry delays. Provider request time, nested calls and graph execution were outside that accounting. The supplied 436.52-second historical run was not repeated.

## 1. Reliability Controls (`foundation/agent_runtime/reliability.py`)
- **Per-Provider Concurrency Caps:** `ProviderReliabilityController` enforces `threading.Semaphore` per provider (e.g., `groq=1`, `openai=3`, `deepseek=2`) so parallel bursts do not exhaust tight `on_demand` TPM tiers.
- **Bounded Backoff & `Retry-After`:** Transient `429` / timeout errors retry up to `max_retries=2`, honoring `Retry-After` headers (capped at `15s`) or exponential backoff with jitter.
- **Quota-Exhausted Checkpoint Pause:** If retries exhaust, `MercurivOpsAgentRuntime.run_turn` returns `AgentTurnResult(interrupted=True, rate_limited=True)` with the LangGraph checkpoint preserved for safe resume.
- **Task-Based Two-Model Routing (`select_model_for_task`):** Routes lightweight `chat`/`classify` tasks to efficient models (`openai/gpt-oss-20b` on Groq) and `planning`/`coding`/`review` tasks to stronger models (`openai/gpt-oss-120b` on Groq).

## 2. Context Efficiency (`foundation/agent_runtime/tool_adapter.py`)
- `retrieve_repository_evidence` caps `limit <= 6` and truncates excerpts to `350` chars.
- `diagnose_ci_iac_k8s` caps returned security findings to `10` items.
- Supervisor history window is bounded to the most recent `6` messages.
