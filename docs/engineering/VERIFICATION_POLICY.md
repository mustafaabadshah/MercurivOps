# MercurivOps Verification & Token-Efficiency Policy

## Risk-Based Testing Pyramid
1. **Preflight (Very Low Overhead):** `ruff check`, `py_compile`, `node --check`, `npm --prefix apps/web run check`. Run after relevant edits before heavier suites.
2. **Focused Unit & Contract Tests (Low Overhead):** `.\.venv-agent\Scripts\python.exe -m pytest <file> -x -q --tb=short` (and `--lf --last-failed-no-failures none` during failure debugging).
3. **API & Runtime Integration (Low Overhead):** FastAPI `TestClient`, `BaseTransport` / TCP loopback harnesses, Deep Agents `ScriptedToolChatModel`.
4. **Real-User Playwright Journeys (Low–Moderate Overhead):** Authenticated Next.js + FastAPI flows using accessible locators and web-first assertions (`--workers=1`). No arbitrary sleeps or AI browser walkthroughs for routine checks.
5. **Final Acceptance (Sequential Only):** Full `pytest -q --durations=15`, `next build`, `test:e2e`, and `test:integration`.

## Evidence Rules
- Keep `controlled`, `socket_loopback`, `hosted_llm`, and `live` evidence strictly separate.
- Never use `--lf` as final milestone regression evidence.
- On Windows hosts, run heavy suites and builds sequentially and measure available RAM before each. Low available RAM is a signal to use smaller batches and lighter configurations, not an automatic halt. Only defer a workload when actual memory exhaustion or system instability makes it unsafe; preserve failure evidence and retry with a lighter or batched configuration rather than skipping verification.
