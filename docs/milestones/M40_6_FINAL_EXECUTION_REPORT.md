# MercurivOps M40.6 execution report

**Verdict** — `M40_6_PARTIAL_SDK_OR_DISCOVERY_IMPLEMENTATION`  
**Readiness** — M40.7 remains gated by the remaining SDK acceptance work. M41 remains closed.

## Baseline and implementation

M40.5 reported 120 passing backend tests and a PostgreSQL skip. The current checkout had no Git HEAD, dependencies passed, and baseline collection found 121 cases. M40.6 preserves the M40.5 patch authorization and reconciliation flow.

The existing registry validates manifest and operation versions, requested permissions, typed handlers, output bounds, and verification hooks. Registered operation summaries also populate the technology capability registry. Reviewed project reads reuse workspace connection settings and the common owner-only lifecycle action. Configuration, project access, current instance revision and source snapshot are checked on invocation and before releasing results. Revocation and restart persistence passed. A legacy SQLite startup probe preserved an existing revoked Knowledge row.

The [Project manifest adapter](../../foundation/v3/project_manifest_connector.py) and its [bootstrap registration](../../foundation/app.py) establish the new capability without a provider-specific change to the Deep Agents supervisor. It parsed the actual fixture file and returned `>=3.11,<3.14` with provenance. A scripted model selected the discovered instance, inspected its schema, invoked it through the shared gateway and used the result alongside scoped stored Knowledge. The control plane recorded an audit receipt. In-flight revocation withheld the result, and reconnect invalidated the prior instance identity.

GitHub and Knowledge retain their existing grant and revocation checks. Local Agent inventory can now be discovered and invoked for a selected project with exactly one eligible enrolled device. Revoking that project's directory grant blocked later invocation. The Connections view renders the new project connection using its shared state, permissions, and capability metadata.

## Acceptance status

| Area | Status | Evidence |
| --- | --- | --- |
| Reviewed project SDK, manifest validation and provisioning | PASS | Typed registration, configuration validation, scope, persistence and revocation |
| Dynamic discovery and governed invocation | PASS for the tested reads | Actual Deep Agents tool sequence, bounded discovery, verified output, audit and revocation |
| Existing connector families | PARTIAL | Existing GitHub and Knowledge reads plus project-scoped device inventory. The full family lifecycle is still provider-specific |
| Shared mutation integration | PARTIAL | The M40.5 path remains in effect. A generic SDK mutation envelope and approval-required discovery are pending |
| Full SDK lifecycle | PARTIAL | Generic credential-backed provisioning, health hooks, and broader operation/status coverage remain open |
| Live validation | NOT RUN | Scripted model and provider fixtures. PostgreSQL integration URL unavailable |

The runtime discovery fixture returned a 423-byte payload for its two offers. Input schemas are inspected individually. This is a local context-size measurement. No internship or commercial live use cases were added.

The full backend rerun passed 122 tests and skipped PostgreSQL. It included the M40.5 real patch subprocess and recovery tests. Ruff and Python dependency checks passed. The rerun followed a fix for upgrading databases that predate the connector settings table.

TypeScript and the production build passed. Three fixture and two FastAPI Edge tests passed. The FastAPI browser run provisioned, displayed, and revoked the Project manifest connector through the common Connections flow.

See the [captured connector result](../../artifacts/m40_6/project_manifest.json), [baseline](../../artifacts/m40_6/baseline.json), and [verification evidence](../../artifacts/m40_6/evidence.json).
