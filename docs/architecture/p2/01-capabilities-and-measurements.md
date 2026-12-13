# Progressive capability disclosure (P2-A)

Installed versions inspected: Deep Agents 0.7.44, LangGraph 1.2.25, LangChain 1.5.2/core 1.9.0; OpenAI integration 1.8.6 and Anthropic integration 1.8.0. No dependency was installed. The maintained framework supplies tool registration/execution, skills, optional subagents, summarization and checkpoint interruptions. MercurivOps supplies typed governed tools, current authority and disclosure middleware, not another dispatcher or reasoning loop.

`ProgressiveTools` uses `wrap_model_call` / `request.override(tools=...)`. All typed tools remain registered; the actual model request exposes three common evidence tools, `discover_agent_tools`, framework `task` and the restricted skill `read_file` reader. No question is forced to use any of them. Discovery returns at most four compact descriptors and adds their exact original typed schemas to the next request. Empty query supports bounded paging through every currently available registered tool. Semantic matching changes order, never authorization. Discovery results are replaced rather than accumulated indefinitely. Framework specialist tools are intersected with their own registered subset, never broadened to the supervisor's full registry.

Existing wrappers continue invocation-time canonical membership, credential, resource, approval and current grant checks. Disclosure checks current run authority, removes revoked repository reads and unavailable connector offers; stale context cannot restore tool access. Framework tools also pass the current-authority middleware. The legacy comparison profile retains broad schema exposure solely as an explicit comparison configuration.

The final denial correction preserves a context denial record when disclosure middleware blocks a stale invocation. A blocked connector discovery also retains its empty capabilities list. The revoked handler is never invoked. These are denial records, not successful provider receipts; context audit callbacks are used only when configured. Retrospective tool-result frames remain separate from live handler progress. Browser assertions check actual run frames and provider-read audit evidence separately rather than treating a finished handler as policy approval or independent verification.

Three maintained pilot skills use native SkillsMiddleware. The initial A checkpoint used a restricted virtual filesystem rooted at `foundation/agent_runtime/skills`; the final C implementation seeds those trusted package files into scoped StateBackend checkpoint files. Only exact maintained skill-file reads are allowed; writes and other file access remain denied. Repository data cannot add skill sources or change authority. Skills contain provenance, scoped advice and explicit untrusted-data rules; they are not permissions. Optional subagents retain parent scope and the shared durable root allowance described in [P2-C](03-durable-allowance-and-usage.md).

## Actual controlled SDK requests

`tests/test_p2_wire.py` invokes real graphs and the installed OpenAI SDK against an in-process HTTP transport. It inspects serialized request bodies, not just registry definitions. Each objective has independently asserted tool selection/output or denial. Raw prompts and credentials are excluded from measurement artifacts.

| Observation | Broad comparison | Compact |
|---|---:|---:|
| Initial total tools | 68 | 6 |
| Initial schema UTF-8 bytes | 29,961 | 5,567 |
| Initial application tools | 60 (including the new discovery tool) | 4 |
| Initial framework tools | 8 | 2 |
| General question requests / cumulative schema bytes | 1 / 29,961 | 1 / 5,567 |
| Repository or CI requests / cumulative bytes | 2 / 59,922 | 2 / 11,134 |
| Discovered resource meter requests / cumulative bytes | 2 / 59,922 | 3 / 17,167 |
| Multi-domain requests / cumulative bytes | 3 / 89,883 | 3 / 16,701 |

The same current graph is used for both variants. The broad comparison includes the new discovery tool; it must not be confused with the historical P1 measurement of 67 total tools / 29,421 bytes or 59 application tools / 18,370 bytes. Initial current-request schema bytes fall by 81.4%; the discovery fixture adds one call but still reduces cumulative schema bytes. Maximum payload and each request's body/schema sizes are recorded in `artifacts/p2/wire/*.json` and the published evidence directory. Bytes are not tokens or model quality. Tokenization, live-provider success, real-model effectiveness and economics remain NOT_RUN.

Nine new graph/discovery cases and seven SDK-wire objectives passed focused verification. Six existing Deep Agents cases also passed in the earlier mixed run. Original runner failures are retained: a nonexistent test path (no tests executed), an observation-list copy bug in the test model, and a test expecting a different path-denial phrase. The exact native path-traversal denial is now asserted; production policy was not weakened.

Framework references reviewed against installed source: [dynamic tools](https://docs.langchain.com/oss/python/langchain/tools), [middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom), [native skills](https://docs.langchain.com/oss/python/deepagents/skills). Subsequent qualification is recorded in the [final gate report](00-implementation-and-gates.md); the nine/seven counts above describe focused A executions and must not be added to later overlapping full runs.
