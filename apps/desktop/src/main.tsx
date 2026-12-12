import { createRoot } from "react-dom/client";
import { invoke } from "@tauri-apps/api/core";
import { WorkspaceApp } from "@web/components/workspace/workspace-app";
import { configureAccountBrowser } from "@web/components/workspace/account-authorization";
import { apiOrigin, configureWorkspaceTransport } from "@web/lib/workspace-api";
import "@web/app/styles.css";
import { nativeSessionFetch } from "./native-auth";

configureWorkspaceTransport(nativeSessionFetch(apiOrigin), "native");
configureAccountBrowser(url => invoke<void>("open_provider_authorization", { url })
  .catch(error => { throw new Error(String(error)); }));
createRoot(document.getElementById("root")!).render(<WorkspaceApp />);
