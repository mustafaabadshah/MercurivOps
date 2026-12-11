# MercurivOps Desktop

Tauri packages the web WorkspaceApp, shared client, CSS and public assets for Windows. The packaged application uses the existing FastAPI backend at its reviewed loopback origin.

Email registration and sign-in issue opaque native bearer sessions. The renderer holds the session in memory and signs in again after restart. Workspaces, conversations, approvals and operation receipts are retrieved from the backend. Web sign-in continues to use HTTP-only cookies.

The WebView allows application navigation and denies new windows. No filesystem, shell, process or HTTP plugin is registered. External-browser identity and a deployable desktop API trust configuration remain deployment work.

## Local verification

Build the frontend with `npm --prefix apps/desktop run build`. From `apps/desktop/src-tauri`, use the installed MSVC profile and run `cargo build --offline --locked --features custom-protocol` to produce the packaged debug executable.

Run `apps/desktop/tests/native_mage_workflow.py` with the project Python environment and `--evidence` pointing to the intended evidence directory. The test requires the existing Tauri driver, a matching Edge WebDriver, a working Windows desktop session, and free loopback ports 8100, 4444, 4445 and 9228. It verifies the compiled executable against an isolated FastAPI backend and a controlled Mage provider. Screenshots mask login inputs and the account label.

The native test uses a [Microsoft-supported WebView2 attach session](https://learn.microsoft.com/en-us/microsoft-edge/webview2/how-to/webdriver) in an owned temporary profile. Debugging arguments apply only to the test process. See the milestone evidence for executed results.
