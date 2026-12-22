# M63 Windows desktop acceptance

> **Historical reconciliation (2026-12-15):** Retained as a historical M63 acceptance report; M63 remains **not accepted** as a current gate and product recovery moved on to P1–P3 (locally verified; see [CURRENT](../CURRENT.md) and [ROADMAP](ROADMAP.md)). Git now has commits on `main` (`a7a3ef7`) and `codex/product-recovery` (HEAD `b66fb1f5f1cb1152894b1e12375286ce18e3da52`, 41 commits, clean tree) with **no remote**; the exact pre-M63.1 tree still cannot be recovered. Sharing and native rebuild gaps noted here were superseded by P1–P3 (including `USER`/`PROJECT`/`ORGANIZATION` sharing and packaged native evidence). Original text, dates, evidence and hashes below are preserved unchanged.

> **Status superseded for parity (2026-12-11):** M63.1 subsequently changed the shared frontend source. No Git baseline exists to recover the exact M63 tree, so Gate M (visual parity) is not retroactively claimed. Current-source web screenshots are in `artifacts/m63/parity-current/`; the native executable predates those changes. See [M63.1 final report](M63_1_FINAL_ACCEPTANCE_REPORT.md) and the updated [parity matrix](../../artifacts/m63/web_desktop_parity_matrix.json). M63 is not accepted on current evidence.

## Product and authority

The packaged desktop executable renders the web WorkspaceApp, shared client, CSS and public assets. The old standalone dashboard and its unused client composition were removed. Desktop email registration and sign-in now use the native bearer exchange. The shared fetch transport binds that credential to the API origin and prevents redirects on authenticated requests. It omits cookies for the desktop API and keeps native credentials in renderer memory. A native restart requires sign-in again.

The API stores domain-separated session digests and uses the existing tenant, project, grant and approval rules. Cookie-authenticated writes require the configured web origin. Native session revocation is scoped to native credentials. Tauri allows only app navigation and registers no host execution commands. M63 uses the reviewed local backend. External-browser identity and a reviewed packaged configuration for an external HTTPS backend remain deployment work.

## Native execution evidence

The packaged executable launched in Windows and its actual WebView2 was attached through Tauri and Edge WebDriver. The controlled journey created the account, workspace and project through the shared UI, verified Mage, granted the reviewed pipeline privileges, streamed Deep Agents tool activity, produced engineering evidence, approved the exact proposal, and queued an operation. An independent worker subprocess executed it. The provider fixture recorded one run, and a separate read matched the successful run to the durable verified receipt. The same conversation, proposal, artifact bundle and receipt were recovered after a fresh process and reauthentication. Revocation denied the next agent preparation, retained the receipt, and produced no further provider effects. Logout removed the native session from the database. [Native execution log](../../artifacts/m63/codex-acceptance/native-final.log)

The app denied six native bridge calls spanning filesystem, shell, process, HTTP, an unregistered command and native window access. The WebView rejected both popup and top-level navigation to a non-app URL. The Windows sandbox could start the executable but lost access to the WebView2 session. The authorized host run used the same built executable and an isolated browser profile, SQLite database, vault and provider state. [WebView2 attachment](https://learn.microsoft.com/en-us/microsoft-edge/webview2/how-to/webdriver)

## Regression corrections

The first complete backend run in a disposable copy recorded 353 passes, seven failures and the external PostgreSQL skip. Two tests assumed an existing evidence directory. The GitOps test reached repository onboarding without declaring the existing controlled repository fixture. Four checks exposed a local deployment launcher that depended on a relative virtual-environment path. The evidence tests now create their output directory, GitOps declares its controlled fixture, and the launcher uses the running application's Python executable. The affected backend and authentication rerun recorded 21 passes. The original failed run is retained with its traces. [Initial backend run](../../artifacts/m63/codex-acceptance/backend-final.log) · [Corrective run](../../artifacts/m63/codex-acceptance/backend-corrective-focused.log)

The first configured browser integration run passed 29 journeys and stopped on the M61 reference process. A temporary health failure discarded the durable checkpoint, and a nonzero Windows cleanup exit could still be reported as terminated. Reconciliation now retains the checkpoint and cleanup uses the actual return code. The regression exercises an unsuccessful first health probe followed by verified recovery. The corrected browser journey observed health and independently checked that the reference process stopped. [Initial browser integration](../../artifacts/m63/codex-acceptance/web-test-integration.log) · [Corrected lifecycle](../../artifacts/m63/codex-acceptance/web-m61-corrective.log)

## Development dependencies

The desktop dependency graph contains Vite 5.4.21 and its transitive esbuild 0.21.5. The reviewed advisories concern development servers. This acceptance launches static assets embedded in Tauri. The repository retains the existing dev versions pending a compatible reviewed upgrade. The npm audit endpoint was unavailable during this run. [Vite advisory](https://github.com/advisories/GHSA-4w7w-66w2-5vf9) · [esbuild advisory](https://github.com/advisories/GHSA-67mh-4wv8-2f99) · [Audit log](../../artifacts/m63/codex-acceptance/desktop-npm-audit.log)

## External gates

Live Mage execution, deployment of generated artifacts, PostgreSQL, production identity, hardened workload isolation, hosted-model validation, and remaining live provider and remote worker checks remain open. DeepSeek credential rotation and Git baseline recovery remain unconfirmed.
