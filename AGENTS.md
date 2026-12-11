# MercurivOps contributor instructions

- Use the [roadmap](docs/milestones/ROADMAP.md) to keep changes within the active milestone. Record pending architecture and security review explicitly.
- Consult the [requirements](docs/product/PRD.md), [architecture and ADRs](docs/architecture/SYSTEM_ARCHITECTURE.md), and [threat model](docs/security/THREAT_MODEL.md).
- Preserve user changes, local runtime state and prototype startup behavior. Keep credentials out of code, chat and artifacts.
- Agents propose actions. Policy and authorized humans approve them. Scoped workers execute, and independent read evidence verifies outcomes.
- Use `python -m py_compile server.py` and `node --check web/app.js` for prototype syntax checks. For docs, verify referenced paths, requirement IDs, ADRs and milestone gates. Record actual check results and state which live validations remain outstanding.
- Work in `E:\MM Office\MercurivOps`. Use the existing v3 architecture contracts and the Deep Agents runtime in `foundation/agent_runtime`. Preserve existing API and backend behavior during changes to the chat-first Next.js workspace.
- On Windows, use the existing `.venv-agent\Scripts\python.exe` for pytest and Ruff. Run one regression suite at a time. Use `npm run check` and `npm run build` in `apps/web` for frontend verification.
- Separate local fixture, live provider, and simulated results. Track commercial release gates separately from internship coverage. Recover context from the latest milestone and its evidence instead of assuming completion.
- Route connectors through tenant-scoped server policy, authorization, approval and verification. Show connection and execution status only when backed by evidence. Keep credentials out of artifacts and model context.
- Commits, pushes, deployment, host installations and spending require explicit authorization.
- **Evaluation Integrity Contract**: Every evaluation case must execute a meaningful check; no unhandled case may default to `PASS`. Evaluation artifacts must derive from actual test execution with independently established expected outcomes, keeping `NOT RUN` distinct from `PASS` and fixture checks distinct from live verification. Historical corrections must preserve original evidence and document exact fixes.
