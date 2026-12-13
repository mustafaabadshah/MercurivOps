# P1 model resolution and readiness

One resolution service, `foundation/model_gateway.py`, consumes the existing provider registry. It does not introduce another credential store. API handlers first enforce current principal/workspace authority, then resolve encrypted WorkspaceProviderKey or the retained legacy OpenAI workspace key. Provider environment credentials are not customer entitlements and are no longer selected by those handlers.

The internal immutable resolution carries requested/effective provider/model, protocol, locally supported streaming/tools/structured output, an opaque credential reference and a stable configuration state/reason. Public readiness excludes credential references, values, endpoints and internal adapter objects. It always distinguishes local validity from live verification (`externally_verified: false`). Invalid keys/models, outages and provider capability mismatches can only be established by an actual authorized attempt; no paid probe runs during readiness/setup.

| State | Meaning |
|---|---|
| NO_MODEL_CONFIGURED | No workspace selection or retained explicit legacy key |
| MISSING_CREDENTIALS | Selected provider requires a workspace key which is absent |
| UNSUPPORTED_CONFIGURATION | Invalid/unsupported model or protocol; requested agent tools unqualified |
| READY_TO_ATTEMPT | Configuration valid locally; connectivity/model access remains unverified |
| LOCAL_EVIDENCE | Explicit deterministic evidence mode; no model intelligence claim |

GET `/workspaces/{id}/model/readiness` reports the selected task's current configuration. POST to the same path checks the question's classified/explicit task and requested agent requirement before Send. These are authorization-scoped configuration reads, without storing the draft or calling a provider. Changes to keys/settings/membership are rechecked by the real invocation. Actual attempt errors remain errors in chat; readiness does not invent a durable provider-health state.

Direct chat and graph construction both use the same resolver. OpenAI-compatible providers retain existing typed endpoints; native Anthropic uses the already-installed `langchain-anthropic` 1.8.0. Installed `anthropic` 2.17.0 uses `httpx2` and bearer API-key auth in the controlled SDK request; the existing direct native transport uses x-api-key. Both are checked against the same authorized synthetic credential and native message endpoint/body, rather than assuming ChatOpenAI semantics.

No task heuristic silently replaces a configured graph model. Explicit task routes remain configuration, and direct fallback is permitted only when an owner configured a valid fallback and no primary output has been emitted. Fallback metadata retains requested identity and identifies effective identity. Unsupported/credential-less fallback is not attempted. No silent local-evidence substitution is permitted.

| Controlled conformance | Actual coverage / boundary |
|---|---|
| OpenAI-compatible direct transport | Exact URL/model/auth/stream request assertions for OpenAI, Groq, Gemini, OpenRouter, Seed, DeepSeek, Mistral and OmniRoute |
| Native Anthropic | Exact direct native request plus maintained SDK native tools/body request |
| Graph SDK | Actual bound-tool requests through OpenAI and Anthropic SDKs into controlled transports |
| Local evidence | Explicit selection, no paid call and accurately labeled output |
| Missing/unknown configuration | Denied, including ambient server key without workspace BYOK |
| Invalid key/model, timeout, interrupted stream | Controlled responses/errors; no fallback substitution |
| Cancellation | Closing direct generator closes its transport without consuming more content; not proof of server/provider cancellation acknowledgement |
| Agent tool support | Uses declared registry capabilities; configurations lacking declared tools stay available for direct Q&A and deny agent use explicitly. Per-model exhaustive tool conformance remains open |
| Tenant/key removal | Readiness/invocation deny foreign workspace, use current saved key and reflect removal |

Fixture conformance is not live provider qualification. No provider/model was added or installed. OpenAI-compatible SDK handling preserves standard fields; provider-specific extended reasoning fields are not newly qualified. References: [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai) and [ChatAnthropic](https://docs.langchain.com/oss/python/integrations/chat/anthropic), reviewed 2026-12-13 against installed versions.
