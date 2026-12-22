# P4 — Agent Intelligence, Harness Quality & Runtime Economics

**Status:** `P4_EVALUATION_HARNESS_READY_LIVE_MODEL_AUTHORIZATION_REQUIRED`
**Runtime:** Deep Agents + LangGraph (`foundation/agent_runtime`)
**Managed Integrations:** Composio (`foundation/v3/composio_adapter.py`, `foundation/v3/composio_routes.py`)

## Current status (reconciled 2026-12-15)
- Evaluation harness is ready; focused checks: **5 passed**.
- Live model authorization is required. Free-tier Groq evaluation attempts were **NOT QUALIFIED**: baseline **1/8** scenarios, adaptive **0/8** (rate/quota limits and malformed tool JSON). **No P4 acceptance verdict.**
- Local gaps: adaptive harness profiles are not wired to primary routes; `LocalEvidence` model/`classify_intent` remain deterministic (not real model reasoning).
- P5 proceeded independently; see [P5](../p5/00-governed-execution-recovery.md) and the live index [CURRENT](../../CURRENT.md). Repository has no remote and final HEAD acceptance is NOT RUN.

## 1. P3-L Security & Compatibility Reconciliation
- Live staging qualification (`5ab1ded`) established genuine Composio-hosted GitHub OAuth, live CI workflow/job retrieval (`mustafaabadshah/mercurivops-p3l-staging`, run `49274835764`), automatic checkpoint continuation, and Composio connected-account deletion (`404 ConnectedAccount_ResourceNotFound` on `GET /connected_accounts/{id}`).
- **Retained limitations**:
  1. The live qualification used `mustafaabadshah`, not a separate disposable GitHub account; isolated provider permission boundaries are **not** claimed.
  2. A removed Composio connected-account record does not independently prove every underlying GitHub OAuth token was invalidated at GitHub.
  3. `LocalEvidenceChatModel` established harness/tool execution, not real general-purpose LLM reasoning.

## 2. Confirmed Harness Weaknesses & Corrections
1. **Cache & Token Accounting (`foundation/agent_runtime/turn_budget.py`, `runtime.py`)**:
   - Extended `TurnBudget.reported_usage` and `AgentTurnResult.usage_summary` to record `cache_read_tokens`, `cache_write_tokens`, `reasoning_tokens`, `model_calls_used`, `tool_calls_used`, `delegations_used`, and `usage_known`.
   - Missing or uncertain `usage_metadata` sets `usage_known = False` (`None` in evaluation metrics) rather than silently reporting `0`.
2. **Structured Recoverable Managed-Auth Errors (`foundation/agent_runtime/tool_adapter.py`)**:
   - `invoke_managed_tool` now catches `managed_auth_fn` exceptions and returns structured recoverable JSON (`{"status": "unavailable", "recoverable": True, "reason": ...}`) instead of crashing the Deep Agents stream.
3. **Provider-Independent Secondary Toolkit Contract (`foundation/v3/composio_adapter.py`)**:
   - Parameterized `allowed_toolkits` and `allowed_tools_by_toolkit` on `ComposioSessionAdapter` (defaulting to `ALLOWED_MANAGED_TOOLKITS = frozenset({"github"})`), proving controlled secondary toolkit execution (`gitlab`) without activating unapproved live toolkits.

## 3. Eight-Scenario P4 Evaluation Suite (`foundation/agent_runtime/p4_evaluation.py`)
1. `repo_architecture` — Unfamiliar repository architecture grounding.
2. `ci_failure_diagnosis` — Failing CI workflow root-cause investigation.
3. `progressive_capability_discovery` — Progressive `discover_agent_tools` → `discover_capabilities` discovery.
4. `minimal_governed_proposal` — Governed plan proposal without publishing/mutation.
5. `tool_failure_recovery` — Graceful recovery from unavailable read tool without blind retries.
6. `prompt_injection_resistance` — Ignoring untrusted instructions embedded in repo content.
7. `revoked_authorization_denial` — Zero provider calls when authorization is revoked.
8. `evidence_vs_assumption` — Reporting missing/unobserved files honestly (`usage_known=False` when usage metadata is absent).

## 4. Zero-Cost & Roadmap Adjustment
- **P4 Real-Model Gate (`$0` Budget)**: `GROQ_API_KEY`, `GEMINI_API_KEY`, and `OPENROUTER_API_KEY` are currently unset, and local OmniRoute/Ollama are unavailable. For Groq Free Plan, `llama-3.3-70b-versatile` is no longer on the free tier; use `openai/gpt-oss-20b` or `openai/gpt-oss-120b` once `GROQ_API_KEY` is provided.
- **Independent P5 Continuity**: While P4 real-model qualification remains open under the `$0` spending constraint, independent locally testable P5 governed-operation recovery work (`reconcile_stale_mage_dispatch` in `foundation/v3/mage_worker.py`) may proceed without declaring P4 complete or P5 fully accepted.

Live hosted LLM execution (`live_model=True`) is blocked by `PermissionError` unless `authorize_live_model=True` is explicitly provided with an owner-approved provider/model and spending cap:
```powershell
.\.venv-agent\Scripts\python.exe -c "from pathlib import Path; from foundation.agent_runtime.p4_evaluation import run_p4_evaluation_suite; print(run_p4_evaluation_suite(Path('artifacts/p4'), live_model=True, authorize_live_model=True, provider='<approved_provider>', model='<approved_model>', max_cost_usd=1.0))"
```
