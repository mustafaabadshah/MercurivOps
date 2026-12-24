# M43 — Complete Product Journey

## Objective

Deliver a coherent, durable project-to-plan experience in the existing MercurivOps workspace. Start with a documentation-planning reference journey using local, controlled data. Preserve ADR-030 v4.1 and the existing application architecture. Treat live integrations, external execution and commercial release qualification as separate gates.

## P0 — Establish the baseline

1. Read `docs/CURRENT.md`, `docs/product/PRD.md`, `docs/architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md`, and `docs/architecture/MERCURIVOPS_MASTER_PRODUCT_ARCHITECTURE.md`.
2. Record the actual branch, HEAD and tracked and untracked changes. Preserve user changes, runtime state and historical evidence. Do not reset, clean, stash, commit or push.
3. Map each reference-journey step to its current code, stored record, UI surface and existing evidence. Mark each result as locally verified, historical, fixture-only, missing or not run. Reconcile stale descriptions with current evidence.
4. Identify the smallest missing connection in the journey. Reuse existing contracts and tests where possible.

## P1 — Project to persisted plan

1. Select a saved project and show its recorded context in the workspace.
2. Submit a documentation-planning objective in Chat using a controlled local model or fixture.
3. Persist the plan with its objective, steps, dependencies, acceptance criteria and available source references. Clearly mark unknowns and missing evidence.
4. Show the same plan identifier, revision and recorded decision state in Chat and Executions. Preserve older records whose state is unknown.

## P2 — Specialist results and interruption

1. Use the existing Deep Agents runtime and versioned document-planning handoff where applicable.
2. Persist structured findings, open questions and references from actual specialist results. Keep reported findings distinct from independently verified facts.
3. Exercise a controlled interruption. Retain partial results and show the recorded outcome when the conversation is reopened.
4. Make refresh read the saved state. Test explicit continuation only where the existing local workflow supports it. Demonstrate that previously completed work is not repeated. If continuation is unavailable, show that limitation and keep the gate open.

## P3 — Consistent execution and verification views

1. Link the plan, run, specialist results, artifacts and verification outcome through stable identifiers.
2. Render status from stored application records. Show unknown, interrupted and partial states explicitly.
3. Evaluate the document against its recorded acceptance criteria using independently established checks. A model's assertion alone is insufficient.
4. Ensure a refresh and later revisit show the same recorded outcome in Chat and Executions.

## P4 — Workspace usability

1. Review Projects, Chat, Executions, Knowledge and navigation on desktop and a narrow viewport.
2. Make loading, empty, partial and failed states distinct. Provide retry for recoverable reads and preserve previously loaded data.
3. Keep project selection consistent when navigating between pages. Ensure keyboard access and clear control labels.
4. Capture reproducible issues as focused browser tests.

## P5 — Qualification

Run focused backend selections sequentially with `scripts/verify.ps1 -Mode focused`. Use `.venv-agent\\Scripts\\python.exe` on Windows for Python checks. Run `npm run check` and `npm run build` in `apps/web`, followed by focused browser journeys against the production frontend and controlled backend where available.

Record actual commands, results, durations and evidence locations. Every evaluation must assert a meaningful expected outcome. Record fixture, local backend and live-provider evidence separately. Do not treat a passing fixture as live acceptance. Avoid repeating unchanged suites without a reason.

## Acceptance matrix

| Journey step | Required evidence |
| --- | --- |
| Project selection | Correct saved project displayed and retained on navigation |
| Planning | Persisted plan with independently checked expected fields |
| Specialist work | Recorded structured result or explicit missing-result state |
| Interruption | Partial result survives reopening |
| Continuation | No repeated completed work in the controlled test, or gate remains open |
| Verification | Recorded outcome tied to explicit acceptance criteria |
| Revisit | Chat and Executions agree after browser refresh |
| Failure recovery | Failed read is visible and retry preserves available data |

## P6 — Release boundary

Report all remaining external, architecture, security and commercial release reviews as separate gates requiring their own authorized qualification. Do not perform live provider operations, spend money, install host software, deploy, commit or push without explicit authorization.

## Deliverables

Produce a concise implementation report and a traceability matrix linking each acceptance item to code, tests, actual evidence and remaining limitations. Update `docs/CURRENT.md` with the observed status. Keep historical evidence intact. Declare M43 locally accepted only when every required local check has executed and passed. List all unrun gates explicitly.
