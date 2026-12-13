# P2 evidence boundaries and correction history

Raw local captures remain in ignored `artifacts/p2`. Published captures are sanitized copies with raw/published SHA-256 provenance. A later passing run never replaces the original failure. Counts from overlapping runs must not be added together. An exit with no cases is not a passing test execution.

## Development corrections

| Capture | Observation | Correction / subsequent evidence |
|---|---|---|
| a-initial | Runner exit 4: nonexistent test module; no cases executed | Correct module selection; no coverage credited to this invocation |
| a-contracts-1 | Seven failures, eight passes | Test oracle observation list was copied by Pydantic; inspect the model's actual list |
| a-contracts-2 | One failure, eight passes | Assert the installed native path-denial wording; do not weaken path policy |
| a-contracts-3 | Nine passes | Corrected discovery contracts |
| A initial Ruff | B008 on Pydantic Field defaults | Annotated field defaults; subsequent Ruff passed |
| b-http-1 | Collection error, runner exit 2 | Correct existing test helper import; b-http-2 executed two real loopback journeys |
| b-browser-1 | Two failures | Disambiguate fixture Mode selector |
| b-browser-2 | Two failures | Supply required Origin on fixture POSTs; preserve production CSRF policy |
| b-browser-3 | One pass, one failure | Reload raced saved conversation identity; save URL at conversation_saved and persist reply before canonical completion |
| b-browser-4 | Two passes | Both live tool/Stop/reload journeys passed after corrections |
| c-runtime-1 | Three passes, one failure | Summary fixture's 1,024 context profile was incompatible with the 4,096 output ceiling. Use a realistic 32,000 profile and filter tools before native summary budgeting |
| c-summary-2 | One pass | Actual native compaction model call traverses shared allowance |
| c-process-1 | Two passes plus pool cleanup AdminShutdown diagnostic | Close the temporary test Session before dropping the owned database; retained original diagnostic, corrected focused run passed |
| c-focused-final-1 | 48 passes, one failure | Direct-fallback fixture used an invalid conversation ID; create an actual new owned conversation |
| c-final-delta-1 | Seven passes | Corrected direct fallback and all six runtime accounting cases, including real SDK stream closure and exhausted-call denial |
| full-backend / full-acceptance | 581 passes, four failures, zero skips in 1,329.16 seconds | The complete execution reached all 585 cases. Failures were test fixtures: string instead of native ModelRequest, missing explicit fixture model selections, and an old missing-key oracle |
| full-corrections | 15 passes, two failures | Remaining fixtures needed the current credential-error wording and a generator with the stream closure contract |
| full-corrections-2 | 17 passes, zero skips | All four affected modules rerun. Budget/deadline, missing credentials, prompt persistence/privacy, and controlled OAuth assertions remain meaningful; application source is unchanged from the full execution |
| final-browser-integration | Stopped after the first observed timeout; later cases NOT_RUN | Older fixtures assumed their newly created workspace was the default. Explicitly select the actual fixture workspace and local model; keep the personal workspace behavior |
| final-browser-backend-1 | Two passes, one failure, 12 not run | Revealed real middleware denial-contract regression: revoked connector discovery omitted capabilities and denied invocations omitted the audit/tool log. Fix retained the block and added truthful denial receipts |
| denial-contracts | 19 passes, two failures | New test offer needed its declared operation metadata; wire denial oracle needed parsed JSON and the newly required denial audit record |
| denial-contracts-2 | 21 passes | Discovery, SDK wire and controlled OAuth cases pass with actual blocked handlers and independent denial-record assertions |
| final-browser-backend-2 | One failure, 14 not run | Receipt disclosure could already be open; use the existing conditional expansion helper instead of a blind toggle |
| final-browser-backend-3 | Three passes, one failure, 11 not run | Old Activity assertions expected policy badges. Assert live handler completion and independently check the actual policy evidence |
| final-browser-remaining-1 | One failure, 13 not run | The selected audit entry was an earlier successful provider read, not the current denial. Capture the current run's structured SSE denial and retain the independent revoked-read API check |
| final-browser-remaining-2 | 14 passes | Corrected remaining first-shard cases, excluding the three already passing journeys |
| final-browser-shard2-1 | Six passes, one failure, six not run | New AWS audit assertion used allow; the cloud domain contract is allowed. Keep exact affirmative decision assertion |
| final-browser-cloud | Seven passes | AWS, Azure, GCP, Kubernetes restart, Helm, GitOps drift and real local reference-application health/cleanup |
| final-browser-mage / final-browser-account | One failure each | Legacy fixtures needed explicit intended workspace and local model selection |
| final-browser-mage-2 / final-browser-account-2 | One pass each | Governed Mage journey and controlled GitLab callback/chat/disconnect now pass |
| final-native-acceptance | Failed after launch, registration, project/connection setup | Legacy native script expected capability · allowed in Activity; current Activity reports actual handler completion |
| final-native-acceptance-2 | Runner exit 0 | Updated progress assertion; retained independent proposal, approval, worker, receipt, restart and revocation checks |
| final-native-acceptance-3 | Runner exit 0 | Screenshot review corrected the historical server stage to Agent run requested; the packaged journey passed again |
| final-full-backend | 586 passes, zero failures/skips, one warning; exit 0 | Fresh execution at frozen source f982170. Pydantic reported unused code alias metadata in the personal-workspace concurrency test; retained in the raw/published log |

`c-direct-compat-1` includes a PostgreSQL skip because that invocation did not load the disposable PostgreSQL environment. This skip is explicit; later configured PostgreSQL executions establish separate evidence. Evaluation self-tests exercise outcome/oracle integrity, not model intelligence. The no-runner evaluation output records eight NOT_RUN objectives.

The first backend reconciliation selected the latest executed outcome per case from `full-backend` and `full-corrections-2`: 585 distinct cases with passing evidence, without adding overlapping runs or claiming one all-green invocation. The full run used the actual dedicated PostgreSQL service. The correction selection contains no PostgreSQL-marked cases; a sandbox DPAPI environment-load attempt before its first invocation was unavailable, so its rerun intentionally needs no database environment load. That reconciliation preceded the subsequent production denial-contract correction. Fresh `final-full-backend` execution now supersedes that historical selection as final-source acceptance; the added denial case brings its actual count to 586.

## Reproduction entrypoints

Use the existing `.venv-agent/Scripts/python.exe`; do not install dependencies. PostgreSQL commands require the existing dedicated synthetic test container and the unprinted environment loaded by `scripts/r11-test-environment.ps1`. Tests create/drop only their owned `mvo_r11_` databases.

```powershell
# Repository root; sequential, not concurrent with browser/native suites.
. ./scripts/r11-test-environment.ps1
$env:PYTEST_ADDOPTS='--junitxml=artifacts/p2/full-backend.xml'
./scripts/verify.ps1 -Mode acceptance -LogDir artifacts/p2/full

# Syntax / static checks (root).
./scripts/verify.ps1 -Mode preflight -LogDir artifacts/p2/preflight

# Web build (root).
npm --prefix apps/web run build

# Browser commands run from apps/web.
Push-Location apps/web
node run-browser-tests.mjs --backend p2-workspace.spec.ts
node run-browser-tests.mjs --backend p1-first-use.spec.ts
npm run test:e2e
npm run test:integration
Pop-Location

# Native builds from root, then offline Rust build from apps/desktop/src-tauri.
npm --prefix apps/desktop run build
Push-Location apps/desktop/src-tauri
cargo build --offline --features custom-protocol
Pop-Location

# Native acceptance from root; uses existing local drivers and packaged binary.
./.venv-agent/Scripts/python.exe -B apps/desktop/tests/native_mage_workflow.py --evidence artifacts/p2/native
```

The commands above are normalized reproduction entrypoints. Actual captures also redirect output and record runner exit codes. Original developer invocations and final-source acceptance are separately identified; a passing earlier slice is not a final full-suite claim. Controlled SDK transport, actual loopback HTTP, real disposable PostgreSQL and packaged Windows UI are distinct evidence classes. None establishes live-provider semantics, native OIDC, signed distribution, hosted operation or release-candidate acceptance.
