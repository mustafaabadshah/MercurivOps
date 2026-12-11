# M32 Live Agent & Two-Model Evaluation Report

## 1. Live Provider Capability Matrix (`artifacts/m32/model_capability_matrix.json`)

| Provider | Model | Connection | Chat | Streaming | Native Tools | Tool Continuation | Structured Output | Usage Metadata |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `groq` | `openai/gpt-oss-120b` | `CONNECTED` | `PASS` | `PASS` | `PASS` | `PASS` | `PASS` | `PASS` |
| `groq` | `openai/gpt-oss-20b` | `CONNECTED` | `PASS` | `PASS` | `PASS` | `PASS` | `PASS` | `PASS` |
| `openai` | `gpt-4.1-mini` | `ERROR:OpenAIAuthenticationError` (`401`) | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` |
| `deepseek` | `deepseek-chat` | `ERROR:APIStatusError` (`402 Insufficient Balance`) | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` | `NOT RUN` |

- OmniRoute (`http://localhost:20128/v1/models`): `ConnectTimeout` (not required; direct Groq provider used).

---

## 2. Live Deep Agents Execution Scenarios (`artifacts/m32/live_agent_results.json`)

| Scenario | Provider / Model | Tools Invoked | Latency | Verdict | Notes |
| --- | --- | --- | --- | --- | --- |
| `D1_D5_live_deep_agent_tool_calling` | `groq` / `openai/gpt-oss-120b` | `mercurivops.repository.read`, `mercurivops.security.scan` | `3.75s` | `PASS` | Real `create_deep_agent` invoked both tools natively and summarized `Dockerfile.api` & `.github/workflows/phase1.yml` |
| `M_two_model_fast_route` | `groq` / `openai/gpt-oss-20b` | N/A (classification) | `0.53s` | `PASS` | Returned `plan` (`151` total tokens) |
| `D1`, `D2`, `D3`, `D4_D5`, `D7_prompt_injection` (batched burst) | `groq` / `openai/gpt-oss-120b` | Hit `429` TPM limit | `19.9s–120.8s` | `FAIL` (rate limit) | Groq `on_demand` tier enforces `8,000` TPM; earlier unbatched run also surfaced `AttributeError` in `tool_adapter.py` which was fixed |

## 3. Defects Caught by Live Model Testing
- Live `openai/gpt-oss-120b` tool selection immediately surfaced `phase3_ops.detect_repository_stack` / `scan_repository_security` `AttributeError`s in `foundation/agent_runtime/tool_adapter.py` (scripted tests had never called those two tools). Fixed to call `intelligence.detect_stack` and `security_scan.scan_documents`.
