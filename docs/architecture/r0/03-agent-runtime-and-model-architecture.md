# Agent and model lifecycle

Installed package metadata returned deepagents 0.7.44, langgraph 1.2.25, langchain 1.5.2 and SQLAlchemy 2.0.58. foundation/agent_runtime/runtime.py:83–125 builds the supervisor, scoped tools, optional specialists, shared middleware, filesystem permission configuration and interrupt on execute_governed_plan_step. resume_turn is a separate path. A graph interrupt and an external approval have different lifetimes; only the server may authorize dispatch.

```mermaid
flowchart LR
 Question --> Context[Membership, project, grants, model settings]
 Context --> Chat[SSE Chat]
 Context --> Run[Agent run]
 Chat --> Graph[run_turn]
 Run --> Graph
 Chat --> Direct[Direct model stream where selected]
 Graph --> Tools[Bound tools and optional specialists]
 Tools --> Graph
 Graph --> Checkpoint[Thread checkpoint or interrupt]
 Graph --> Reply[Result, evidence and tool metadata]
 Direct --> Reply
```

/chat at foundation/app.py:1780 onward assembles history and persists conversation results. On the graph branch it waits for run_turn, then emits tool, plan, interrupt and answer events; a visible stream alone does not prove token-by-token graph execution. The alternative branch consumes models.stream_model and can fall back before output. /agent/run at 2182 checks workspace, repository freshness, selected cloud connections and tool exclusions, constructs another ToolRuntimeContext and records a run. Both reach deep_runtime.run_turn. Equivalence of routing, persistence, cancellation and budget enforcement across every path is unproven.

model_adapter.py:79–113 selects a catalog model, explicit key or environment key; unknown provider, absent required key or unresolved model can produce LocalEvidenceChatModel. A response can therefore succeed while hosted reasoning was unavailable. Surface the effective execution mode in the persisted result. Provider catalog entries including Groq, Gemini and OpenRouter are configuration evidence. Tool calling, JSON schema, streaming, window size and error handling require provider/model-specific conformance. Keep platform and customer keys separately attributable. Require explicit allowed fallback and tenant budget reservation on both direct and graph paths. The adapter disables SDK retries and sets a timeout. TurnBudget limits calls/tools/retries within a graph turn. Paid cost settlement across requests is open.

Use adaptive selection and optional delegation for investigation. Keep deterministic execution for approved writes, grants and receipts. Expose structured requirements, architecture and pipeline stages as callable tools for jobs needing repeatability. Bounded working memory and compact tool discovery are useful harness principles. Evaluate a separate harness only if paired tasks show concrete deficits in citation fidelity, denied authority, latency or cost. Compare equivalent tasks on the same model/budget. Development-agent productivity measures do not qualify customer runtime. Distributed checkpointing, context compaction fidelity and disconnect-triggered cancellation require dedicated validation.

**Resume and accounting detail.** runtime.py:173–249 binds the thread to a workspace, supplies the last six explicit history messages and calls graph.invoke synchronously. It handles quota/cooldown as interruption and records usage from returned messages. app.py:2281–2347 requires an owner to resume, reloads the approved plan digest and expiry, and rebuilds current tool permissions. runtime.py:252–289 constructs a fresh TurnBudget for resume and invokes Command(resume=...). Per-invocation limits therefore cannot serve as a durable lifetime budget. The defaults are 90 seconds, 12 model calls, 24 tool calls, four delegations and 15 seconds of retry delay. Client AbortController does not alone demonstrate cancellation of graph.invoke or provider charges. Measure this boundary before offering a Stop guarantee. Six-message history truncation is distinct from semantic compaction of checkpoint state.
