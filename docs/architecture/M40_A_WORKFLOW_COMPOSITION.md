# M40-A Workflow Composition and Safety Boundaries

Status: **M40-A local/offline implementation** (M40 overall remains **PARTIAL**).
This document describes the production runtime composition added for M40-A. It
does not re-open accepted P7.3 or logging-hardening scopes, does not claim
production readiness, keeps P6.7L separate, and keeps GitHub write execution
**DISABLED**.

## 1. Normal application startup composition

`foundation.app.create_app()` composes the engineering workflow runtime from
validated environment configuration by calling
`foundation.v3.workflow_composition.compose_workflow_runtime()`. Normal startup
no longer relies on test-only `app.state` injection. Invalid or incomplete
configuration raises `WorkflowConfigurationError` and startup fails closed; the
SQLAlchemy engine created during composition is disposed before re-raising.

The composed runtime exposes `app.state.workflow_*` dependencies and a
non-secret composition summary (`m40a.composition.v1`) containing evidence mode,
lease seconds, workspace base directory, proposer mode and offline flag, live
authorization state, source resolver mode, validation contract revision/tool IDs,
validation isolation probe result, `write_execution_enabled: false`, and
`github_writes_disabled: true`.

### Environment contract

| Variable | Values / default | Notes |
| --- | --- | --- |
| `MERCURIVOPS_WORKFLOW_EVIDENCE_MODE` | `m50` (default), `managed_only`, `managed_investigation` | Invalid values fail closed. |
| `MERCURIVOPS_WORKFLOW_LEASE_SECONDS` | integer `300` (default), range `1..3600` | Invalid values fail closed. |
| `MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR` | absolute path; default `<temp>/mercurivops-workflow-workspaces` | Must be an existing directory; symlinks and reparse points are rejected component-by-component. |
| `MERCURIVOPS_WORKFLOW_PROPOSER_MODE` | `disabled` (default), `offline_deterministic`, `offline_scripted_fixture`, `live` | Offline modes are explicitly labelled `OFFLINE_DETERMINISTIC_MODEL` / `OFFLINE_SCRIPTED_MODEL`. |
| `MERCURIVOPS_WORKFLOW_LIVE_PROVIDER` | validated provider id or unset | Validated whenever set, even outside `live` mode. |
| `MERCURIVOPS_WORKFLOW_LIVE_MODEL` | model id or unset | Required with provider for live authorization. |
| `MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD` | non-negative finite number, default `0` | Cost guard input. |
| `MERCURIVOPS_WORKFLOW_LIVE_VERIFIED_ZERO_COST` | truthy flag, default false | Cost guard input. |
| `MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED` | truthy flag, default false | Separate operator live-authorization switch. |
| `MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE` | `disabled` (default), `configured_roots`, `local_directory_grants` | Invalid values fail closed. |
| `MERCURIVOPS_WORKFLOW_SOURCE_ROOTS` | JSON object `{repo_key: absolute_dir}` | Required for `configured_roots`; max 100 entries; no symlink/reparse traversal. |
| `MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON` | absolute path to trusted Python executable | Resolved by the validation contract; `python-pytest` is the only trusted tool. |
| `MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION` | `fail_closed` only | Any other mode fails closed because no approved isolation backend exists in this environment. |

Workspace BYOK credential material is resolved server-side through
`build_workspace_credential_resolver`; it is not logged, returned in API
payloads, or written to traces.

## 2. Proposer permission vs live-provider authorization

Requesting a diagnosis/proposal is a workspace-authorized action and is
recorded in workflow audit. It is **separate** from permission to call a live
paid model provider:

- Workspace membership/role never implicitly authorizes live provider use or
  decryption/use of BYOK credentials for a live call.
- Live mode requires `MERCURIVOPS_WORKFLOW_PROPOSER_MODE=live`, the separate
  operator switch `MERCURIVOPS_WORKFLOW_LIVE_MODEL_ENABLED`, a supported
  non-local provider and model, a satisfied cost guard or verified zero-cost
  flag, and a configured workspace BYOK model. Missing conditions fail with
  explicit reasons such as `LIVE_MODEL_NOT_ENABLED`.
- Model-authorization state is recorded separately from proposer execution in
  workflow audit/API output. Actor ids that resolve to model/agent identities
  are rejected for human approval actions.

Live hosted-model qualification is **NOT_RUN** (M40-B, unauthorized).

## 3. Immutable, revisioned execution plans

`foundation.v3.execution_plan` persists engineering execution plans in the
additive table introduced by migration `p7_002_execution_plans` (schema
revision `p7_002`).

- A plan is immutable once persisted. A changed diagnosis, evidence set,
  proposed patch, or validation contract creates a new revision with a new
  content digest; revisions form a supersession chain.
- Plan records are canonicalized and digest-verified on read. Tampered or
  mismatched payloads are rejected (`409`).
- Approval/rejection is bound to `plan_id`, `plan_revision`, and `plan_digest`
  (with evidence digest, patch digest, and validation contract revision).
  Stale revisions, wrong digests, and mismatched bindings are rejected without
  mutating state.
- `approval_binds_plan` and decision records expose the binding; rejection
  preserves the binding under `plan_binding`.
- Approval is a **decision only**: `execution_permitted: false`,
  `write_execution_enabled: false`, reason `P7_1_WRITE_EXECUTION_DISABLED`.

Migration `p7_002` was verified on SQLite in unit/E2E tests. Disposable local
PostgreSQL migration/restart was **NOT_RUN** because no local PostgreSQL
binary, service, or test URL is available on this host.

## 4. Bounded validation capability boundary

Validation is a restricted capability boundary, not an arbitrary command
runner.

- The only trusted tool is `python-pytest`, resolved from trusted configuration
  (`MERCURIVOPS_WORKFLOW_VALIDATION_TOOL_PYTHON`).
- Arguments use a fixed typed schema: only `--tb=short`, `-x`, and
  `--disable-warnings` flags are allowed, with bounded workspace-contained
  path positionals (up to 8); all other flags, shell metacharacters, path
  traversal, and out-of-workspace paths are rejected.
- The child environment is sanitized; secrets and credential variables are not
  passed. Output is bounded and redacted.
- Execution requires an isolation backend whose `probe()` proves network denial
  and workspace filesystem containment.
- `FailClosedIsolationBackend` is the only production backend. On this host
  `probe()` returns `available: false`, `backend_id: "fail_closed_unconfigured"`,
  `enforced_controls: []`. Validation therefore blocks with
  `VALIDATION_ISOLATION_UNAVAILABLE` and the workflow records a
  `not_validated` outcome instead of claiming a validated patch.
- This boundary is never weakened to pass tests. The test-only
  `TestOnlySimulatedIsolationBackend` lives in `tests/support_m40a_validation.py`,
  is explicitly labelled `test_only: true` / `os_enforced: false`, is attached
  only by tests, and is never imported by `foundation/` or `migrations/`.
- OS-enforced validation isolation on this host is **NOT_RUN** (fail-closed).

## 5. Decision-only approval and no-write boundary

- Workflow routes expose start/list/run-list/get/resume/approve/reject only;
  there is no `/execute` route in `foundation/v3/workflow_routes.py`.
- `execute_approved_github_change` is not wired into the workflow integration
  or routes. `P7_1_WRITE_EXECUTION_DISABLED` and
  `P7_3_WRITE_EXECUTION_DISABLED` are preserved.
- Managed Composio GitHub execution remains restricted to the six-tool
  read-only allowlist (`ALLOWED_GITHUB_READ_TOOLS`) with `EXCLUDED_META_TOOLS`
  denied by server-side policy. The sentinel/allowlist behavior is unchanged.
- The workflow UI shows plans, validation status, model authorization, approval
  binding, and the write-disabled banner; it exposes no execute action.

## 6. Known gaps (recorded, not fabricated)

Offline product-experience validation (`tests/test_m40_a_product_validation.py`,
artifacts under `artifacts/m40/m40_a/product-validation/`) records these open
product gaps in the M40-A defect register:

- `M40A-D-001`: chat path does not orchestrate/delegate into the governed P7
  workflow or Deep Agents; legacy direct chat stream runs separately.
- `M40A-D-002`: no OS-enforced validation isolation backend on this host;
  validation fails closed.
- `M40A-D-003`: CI job logs are not in the managed six-tool allowlist;
  `CAPABILITY_GAP_CI_JOB_LOGS` is surfaced explicitly (separate phase).
- `M40A-D-004`: chat cannot select/execute managed connector read tools.
- `M40A-D-005`: no dedicated uploaded-document ingestion path; project chat
  retrieval reads `ProjectSourceRecord.snapshot_json` only.
- `M40A-D-006`: live hosted-model quality and live Deep Agents qualification
  are separate M40-B scope (NOT_RUN).

## 7. Verification map

| Area | Evidence |
| --- | --- |
| Runtime composition | `artifacts/m40/m40_a/logs/pytest-m40-a-unit.log` |
| Plan lifecycle and authorization | `pytest-m40-a-unit.log`, `pytest-m40-a-e2e.log`, `pytest-m40-a-product-validation.log` |
| Offline authenticated E2E + restart | `artifacts/m40/m40_a/logs/pytest-m40-a-e2e.log` |
| Offline product scenarios A–E + failures | `artifacts/m40/m40_a/product-validation/scoring-report.md` |
| Static no-write/allowlist proof | `artifacts/m40/m40_a/static-no-write-allowlist-proof.txt` |
| Frontend contracts and typecheck | `artifacts/m40/m40_a/logs/web-contracts.log` |
| Baseline preservation | `artifacts/m40/m40_a/baseline-preservation-report.md` |
