# Verification and acceptance

Initial diagnostic command: .venv-agent/Scripts/python.exe -m pytest tests/test_r0_1_qualification.py -q --tb=short. Exit 1, 2 failed and 5 passed. Both failures were stale-process ownership denial oracles. Remaining passing diagnostics characterize local fallback, fresh invocation budgets, consumed-plan durability and omitted Mage recovery state. Expected outcomes were independently specified by the qualification questions.

The post-fix focused run, production build and controlled geometry journey write exact outputs under evidence/. Final results will be appended after completion. Previous 394/32/8/native counts belong to the prior implementation and are not new R0.1 outcomes.

PostgreSQL test and migration URLs absent. langgraph-checkpoint-postgres distribution absent. No live model or cloud mutations invoked. Live consent, provider credentials, production identity, KMS, object storage, hosted isolation, signed release, restore and rotation confirmation remain external gates.

| Gate | Current qualification |
|---|---|
| A Baseline | PASS. All original 24 hashes matched, dedicated UI and R0 local commits |
| B Checkpoints | PARTIAL. Narrow cross-process ownership repaired; concurrent checkpoint state and PostgreSQL pending |
| C Models/budgets | PARTIAL. Fallback/reset reproduced; full conformance matrix and durable accounting pending |
| D Worker crashes | PARTIAL. Claimed-state omission reproduced, existing ambiguity controls tested; full kill/fencing matrix pending |
| E Authorization | PARTIAL. Canonical contract defined, selected negative suites available; complete boundary coverage pending |
| F PostgreSQL | BLOCKED. Migration strategy specified, required DB/saver unavailable |
| G UX/native | PARTIAL pending final browser/native evidence; logo assets and broader accessibility remain open |
| H v4 decision | PASS as recommendation with explicit unknowns, owner review required |
| I R1 sequence | PASS. R1.1–R1.6 dependency and acceptance plan |
| J Integrity | PASS. Historical/fixture/live evidence distinguished, incomplete checks remain explicit |

Verdict R0_1_LOCAL_QUALIFICATION_PARTIAL_EXTERNAL_GATES_OPEN. A future contract is not an implemented guarantee.

## Check sequence and scope

Focused backend (before explicit-model error fix) completed with exit 0, 45 passed. Policy/model/worker suite completed with exit 0, 33 passed. Six controlled browser journeys passed before the second menu-layout correction. Captured patch journey also passed but exposed an assertion selector error by visual inspection. The corrected selector and final layout are rerun independently and supersede those layout assertions.

Commands for the final source state:
- .venv-agent/Scripts/python.exe -m pytest tests/test_r0_1_qualification.py tests/test_m31_deep_agents.py tests/test_m33_lifecycle.py tests/test_m39_continuous_knowledge.py tests/test_m40_foundation.py tests/test_m58_azure_mutations.py tests/test_m61_1_mage_worker.py tests/test_m63_1_chat_exclusions.py tests/test_m63_1_connection_sharing.py tests/test_m63_native_session.py tests/test_product_account_oauth.py -q --tb=short
- npm run check and npm run build in apps/web
- node run-browser-tests.mjs --backend backend-workspace.spec.ts --grep "reviews and approves a project chat patch" --workers=1, then npm run test:e2e in apps/web
- npm run build, then cargo build --manifest-path src-tauri/Cargo.toml --features tauri/custom-protocol --offline in apps/desktop
- .venv-agent/Scripts/python.exe -B apps/desktop/tests/native_mage_workflow.py --evidence artifacts/r0.1/final-native
- Ruff on both changed runtime modules and the new qualification test
- .venv-agent/Scripts/python.exe -m py_compile server.py and node --check web/app.js

Earlier packaged workflow passed on df045504424e48058bdd9ecb3c16b82f965c7a81e20c0b938d95f117dd4cfbda, before the final menu-flow change. Final native qualification requires the rebuilt executable. New tests use synthetic credentials and disposable data.

## Final client checks

TypeScript and production Next build exit 0. Corrected visible-menu controlled patch journey exit 0, 1 passed. Workspace fixture run exit 0, 8 passed and 32 integration cases intentionally skipped by the fixture-only environment. These skips remain NOT RUN in that command. Six affected controlled journeys passed in the earlier run.

Desktop TypeScript/Vite and offline Cargo builds exit 0. Final packaged Windows workflow exit 0, covering native bridge denials, session, scoped discovery, proposal, explicit review, independent worker, restart, receipts, revocation and sign-out. Executable SHA-256 e50669645aaf4878689a9f33369b5b7e7ee505609d48f41708fce9b87eb6fcdd. Logs final-native-build.log, final-native-cargo.log and final-native-workflow.log preserve exact evidence.

Ruff, prototype Python compile, prototype JavaScript syntax and whitespace checks exit 0. Document structure, local links, finding IDs and unchanged baseline file hashes validated. Final screenshots are under artifacts/r0.1/final-ui and artifacts/r0.1/final-native. Provider logo acquisition and full assistive-technology coverage remain open under gate G.

Final affected backend regression exit 0, **79 passed, zero skips**, in 276.83 seconds. This run includes the new ownership/model tests, lifecycle/reliability, Azure mutations, Mage worker, two-tenant sharing, native session and account authorization checks. Runtime and UX fixes are committed at 80f154c. The original 24 files were checkpointed at ea7ad7e and R0 at 7a1d88c.

All feasible selected checks finished. Full historical regression was not rerun; the final affected suite covers changed runtime entry points and safety boundaries. The exhaustive provider conformance and OS-kill matrix remains partial, as described in reports 02 and 03. No R1.1 implementation started. Architecture/security review and owner policy choices remain pending.
