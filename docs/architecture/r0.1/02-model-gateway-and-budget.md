# Model gateway and whole-run budgets

R0-MODEL-001. The new controlled tests establish missing OpenAI credentials and an unknown provider selected LocalEvidenceChatModel before the fix. The initial characterization reproduced substitution. The narrow fix raises a configuration error for missing/unknown configured providers and retains explicit local mode. Tests now assert that denial. Budget construction after a simulated consumed invocation returns a full new allowance; runtime.resume_turn creates a fresh budget. Fixing lifetime metering needs durable R1 state.

| Conformance case | Current implementation / qualification |
|---|---|
| Requested/effective identity | Catalog resolution exists, persisted per-attempt effective identity is incomplete |
| Missing key / unknown provider | Substitution reproduced and fixed at graph model construction; direct-path parity remains PARTIAL |
| Invalid key | Provider exception classification and tests exist, no live invocation |
| Timeout, rate limit, bounded retry | Reliability controller and shared TurnBudget exist, focused existing tests selected |
| Tool capability mismatch / no tools | Adapter exposes OpenAI-compatible calls; per-model capability metadata and rejection matrix remain NOT_VERIFIED |
| Interrupted streaming | Direct response stream and synchronous graph invoke have distinct cancellation semantics |
| Explicit fallback | Direct route setting permits fallback before emitted output. Graph adapter has separate local fallback semantics |
| Disabled fallback | Must deny every substitution except explicit local evidence choice; not fully enforced |
| Local evidence | Identified in local model text, metadata/persisted requested vs effective trace needs parity |
| Approval resume / multiple invocations | New TurnBudget per call, full-run reservation absent |
| Measured vs estimated tokens | Runtime usage tracker and UsageEvent exist, consistent durable distinction remains incomplete |
| Key isolation | Workspace key storage and scoped broker exist, live provider conformance NOT_VERIFIED_LIVE |

Required decision: fail missing/unsupported configured provider visibly, allow local evidence only as explicit mode, and never search another tenant's key. Environment/platform keys need explicit entitlement and cost owner. Every attempt records requested and effective provider/model, fallback policy decision, key handle identity, capability compatibility and error category. No credential value enters those records.

R1 budget contract: reserve run money/tokens/calls atomically for tenant and principal before work. Retry, specialist delegation and every resume consume the same balance. Estimate before dispatch and settle measured usage idempotently by attempt ID. On timeout/cancel retain conservative unknown consumption until provider reconciliation or expiry policy. Persist reservation and release evidence even after crash. User Stop must describe whether provider cancellation was acknowledged. Add fixtures for all rows before routing both direct and graph paths through the contract. Hosted model verification remains explicitly NOT_VERIFIED_LIVE.
