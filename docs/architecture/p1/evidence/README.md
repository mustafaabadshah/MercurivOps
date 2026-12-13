# P1 verification evidence

These are local, controlled-provider checks from 2026-12-13. No paid/live model, cloud operation or external account consent was exercised. [Test accounting](test-accounting.json) is computed from actual JUnit case results, with failure/error/skip handled explicitly. It does not add overlapping runs or manufacture PASS for unexecuted cases. [Provenance](provenance.json) identifies the unchanged ignored raw captures and published hashes. Text publication strips a UTF-8 BOM and redacts credential-bearing PostgreSQL URLs, long bearer values and JWTs if present. Original failed outcomes remain failed.

The [source manifest](source-manifest.json) hashes the 48 changed implementation/test files at implementation commit `74b6afe0a9f2f500f65e94149f0990119605ac65`. Hashes describe working-tree bytes; Git can normalize text line endings. The baseline was clean `eef41e421df841f3951f66183d84eb2e0ad91bf4`. No persistence migration or installed dependency changed.

## Backend execution and corrections

| Capture | Actual result | Exit | Interpretation |
|---|---|---|---|
| [compatibility-initial](compatibility-initial.txt) | 30 passed, 4 failed, 1 skipped | 1 | Original implicit-local/mocked-call assumptions reproduced |
| [gateway-focused-1](gateway-focused-1.txt) | 50 passed, 1 failed, 1 skipped | 1 | Installed native SDK requires httpx2 transport |
| [gateway-contracts-2](gateway-contracts-2.txt) | 23 passed, 1 failed | 1 | Installed SDK uses bearer key auth; direct legacy native transport uses x-api-key |
| [gateway-contracts-3](gateway-contracts-3.txt) | 24 passed | 0 | Correct exact wire expectations; no credential assertions removed |
| [affected-regression](affected-regression.txt) | 94 passed, 4 failed, 1 skipped | 1 | Additional controlled fixtures needed explicit evidence selection |
| [final-regression](final-regression.txt) | 230 passed, 1 failed, zero skips | 1 | M35 independent-process fixture missed by initial migration |
| [final-delta](final-delta.txt) | 26 passed, 1 failed | 1 | M35 fixed and passed; rename denial expected 403 instead of existing 404 |
| [name-correction](name-correction.txt) | 1 passed | 0 | Correct expectation, unchanged server privacy policy |
| [metadata-final](metadata-final.txt) | 2 passed | 0 | Owner naming, PATCH preflight/CSRF, early model guard and agent-mode readiness |
| [remaining-fixtures](remaining-fixtures.txt) | 27 passed | 0 | Remaining seven controlled legacy modules explicitly select evidence |

The reconciled affected selection has **259 distinct cases with passing evidence**, not a fresh full-suite pass. Gateway, M35 and metadata corrections replace earlier results only in the current-case reconciliation; historical run totals are unchanged. The 231-case core run predates the final small API changes; unchanged passes are reused, and affected deltas ran against the corrections. There are 36 actual PostgreSQL cases in the core run. The dedicated container's [first cleanup query](postgres-cleanup.txt) ran before PostgreSQL was ready and failed; the [readiness-gated correction](postgres-cleanup-final.txt) returned zero temporary databases and stopped the container. No database was deleted by the cleanup check.

## Browser, native and builds

| Capture | Actual result / exit | Boundary |
|---|---|---|
| browser-first-use-1 / -2 / -3 | 3 failed / 2 passed + 1 failed / 2 passed + 1 failed; exit 1 each | Preserved test selectors and real focus/overflow defects |
| [browser-first-use-final](browser-first-use-final.txt) | 3 passed; exit 0 | Initial corrected P1 journey |
| [browser-final-state](browser-final-state.txt) | 2 passed, 1 failed; exit 1 | Later owner rename exposed missing PATCH preflight |
| [browser-metadata-correction](browser-metadata-correction.txt) | 1 passed; exit 0 | Actual backend correction; all three current P1 cases have passing evidence |
| [browser-fixtures](browser-fixtures.txt) | 11 passed, 32 intentionally skipped; exit 0 | Existing mocked suite, not the full integrated browser suite |
| [native-workflow-initial](native-workflow-initial.txt) | failed; exit 1 | Immediate restart title assertion observed opening splash; [original screenshot](native-initial-failure.png) |
| [native-workflow-final](native-workflow-final.txt) | passed; exit 0 | Same executable, bounded title wait; recorded A–G, I and M stages, controlled Mage/independent worker |
| [web-build-final-state](web-build-final-state.txt) | passed; exit 0 | Next.js production output, final frontend source |
| [desktop-build](desktop-build.txt) / [native-build](native-build.txt) | passed; exit 0 each | TypeScript/Vite and offline custom-protocol Cargo build |
| [preflight](preflight.txt) | failed; exit 1 | Sandbox denied host RAM query before checks |
| [preflight-owner](preflight-owner.txt) | passed; exit 0 | 1.22 GiB RAM; Ruff, prototype syntax and web TypeScript |
| [ruff-final](ruff-final.txt) | passed; exit 0 | Includes final test/harness edits |

Native executable SHA-256: `a9dfc6a3d96073695de0fa25e143b010d924514cc8773d9203e80ff51c1d4146`. This is a local dev-profile packaged binary, not signed distribution or native OIDC qualification. The browser uses installed Edge and the existing isolated backend harness. Registration-to-chat requires four interactions versus P0's six. Ten interactions reach a controlled configured response; actual-model meaningful-answer time remains NOT_RUN. Draft reload persistence is not claimed.

## Runner entrypoints

Run sequentially from the repository root using existing dependencies. These are reproducible runner entrypoints, with historical shell redirection/environment wrappers normalized; earlier full shell command strings were not captured. Selection lists and JUnit files preserve actual executed cases. Do not rerun all of these simply to review the report.

```powershell
# Existing dedicated PostgreSQL only; wait for pg_isready after start.
. ./scripts/r11-test-environment.ps1
docker start mercurivops-r11-postgres
$p1Selection = Get-Content docs/architecture/p1/evidence/final-selection.txt
.venv-agent/Scripts/python.exe -B -m pytest @p1Selection -q --tb=short --junitxml=artifacts/p1/final-regression.xml

.venv-agent/Scripts/python.exe -B -m pytest tests/test_p1_model_gateway.py tests/test_p1_workspace_names.py tests/test_m35_local_agent.py::test_multiprocess_local_agent_e2e_lifecycle -q --tb=short --junitxml=artifacts/p1/final-delta.xml
.venv-agent/Scripts/python.exe -B -m pytest tests/test_p1_workspace_names.py -q --junitxml=artifacts/p1/metadata-final.xml
```

The following final remaining-fixture and static invocations were executed with these arguments (output redirection omitted):

```powershell
$env:PYTHONPATH = (Get-Location).Path
$selection = Get-Content artifacts/p1/remaining-fixture-selection.json | ConvertFrom-Json
.venv-agent/Scripts/python.exe -B -m pytest @selection -q --junitxml=artifacts/p1/remaining-fixtures.xml
.venv-agent/Scripts/python.exe -m ruff check foundation tests services migrations apps/desktop/tests/native_mage_workflow.py
```

Other actual runner entrypoints:

```powershell
./scripts/verify.ps1 -Mode preflight -LogDir artifacts/p1/preflight
npm --prefix apps/web run build
npm --prefix apps/desktop run build
# In apps/desktop/src-tauri:
cargo build --offline --features custom-protocol
# In apps/web:
node run-browser-tests.mjs --backend p1-first-use.spec.ts
node run-browser-tests.mjs --backend p1-first-use.spec.ts --grep "model errors"
node run-browser-tests.mjs workspace.spec.ts
# Back at repository root:
.venv-agent/Scripts/python.exe -B apps/desktop/tests/native_mage_workflow.py --evidence artifacts/p1/native
.venv-agent/Scripts/python.exe -B docs/architecture/p1/evidence/measure-p2.py
```

The measurement command requires the root in PYTHONPATH and an existing artifacts/p1 output directory. [P2 measurements](p2-baseline.json) derive from a real graph invocation with a scripted model, not model quality or token accounting. P2 implementation has not started. Live model access, commercial acceptance, independent architecture/security reviews and other [external gates](../00-implementation-and-gates.md#open-external-gates) remain open.
