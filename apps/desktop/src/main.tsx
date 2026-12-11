import { createRoot } from "react-dom/client";
import { WorkspaceApp } from "@web/components/workspace/workspace-app";
import { apiOrigin, configureWorkspaceTransport } from "@web/lib/workspace-api";
import "@web/app/styles.css";
import { nativeSessionFetch } from "./native-auth";

configureWorkspaceTransport(nativeSessionFetch(apiOrigin));
createRoot(document.getElementById("root")!).render(<WorkspaceApp />);
