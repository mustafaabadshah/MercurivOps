# M61 continuation III — operational composition and adaptive strategy

**Verdict:** `M61_PARTIAL_OPERATIONAL_WORKFLOW`
**M61.1 readiness:** `M61_1_ENTRY_BLOCKED_BY_M61_LOCAL_DEFECT`

Continuation III delivered the primary objective — composing engineering intelligence with governed local deployment — plus evidence-based adaptive strategy selection.

## 1. Operational composition

`foundation/v3/operational_workflow.py`:

- `onboard_source` reads the reference application, detects the framework (FastAPI), entry point, runtime, health path and expected marker, and computes a source digest.
- `select_deployment_strategy` chooses an eligible strategy from actual constraints.
- `compose_operational_workflow` links the source evidence, constraints, strategy and a governed `LocalProcessProposal` into an `OperationalWorkflowRecord`.
- `POST /operational/compose` runs the composition and prepares the actual deployment via `LocalDeploymentMutations`.

## 2. Adaptive strategy — contrasting cases

- **Case A** (lightweight local application, no constraints): `local_process`, executable, produces a real proposal.
- **Case B** (`container-only` requirement, no runtime): `container`, non-executable, `blocked_reason=container_runtime_unavailable`, no proposal — it does **not** silently fall back to an incompatible process deployment.
- **Case B′** (`container-only` + available runtime): `container`, executable.

## 3. Verification

- 4 operational workflow tests pass (onboarding, contrasting strategy cases, composition, blocked container-only).
- 14 M60+M61 focused tests pass.
- ruff, py_compile: PASS.

## 4. Remaining

- Frontend (Chat/Projects/Executions) operational experience.
- Deep Agents same-thread integration.
- Independent `--provider local` worker lifecycle.
- Integrated Playwright journey and full regression/browser acceptance.

## 5. Evidence

- `artifacts/m61-continuation-iii/progress.json`
- `artifacts/m61-continuation-iii/final_source_manifest.json`

Actual external deployment, production identity, hardened isolation, PostgreSQL, hosted models, credential rotation and Git baseline recovery remain external gates.
