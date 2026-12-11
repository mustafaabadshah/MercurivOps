# Shared Client Integration Contract (M35)

Web (`apps/web`), CLI (`cli/mercurivops.py`), and future Desktop (Tauri) / VS Code IDE clients share one backend contract:
- **Device Identity & Enrollment:** `POST /workspaces/{id}/devices/enroll/start` -> `POST /workspaces/{id}/devices/enroll/complete`
- **Directory Grants:** `POST /workspaces/{id}/devices/{dev}/grants` & `.../revoke`
- **Operations & Snapshots:** `POST /workspaces/{id}/devices/{dev}/operations` & `GET .../operations/{op_id}`
- **Chat Integration:** `POST /workspaces/{id}/chat` with `project_id` and `event: project` / `status` / `evidence` / `plan` / `delta` / `done` SSE events.
- **M35 Boundary:** Desktop and IDE clients remain planned (`M62–M69`); no desktop shell or VS Code extension is claimed implemented in M35.

## M40.4 connector routes

Authenticated workspace sessions can list the three built-in connection families with `include_all=true` and retrieve instances by connector and target. Workspace owners can connect or revoke through the common action route. Local Agent activation continues through device enrollment. Service-token authorization for the new routes and the first-party adapter SDK lifecycle remain pending.

## M40.6 project connector SDK

The catalog describes the configuration schema for managed project reads. Owners provision the selected project using the existing connect route. `POST /connectors/invoke` accepts the current instance, project, capability, schema version, and typed arguments for a project read and returns a verified evidence receipt. A stale instance can be replaced by retrieving its current connection. This route requires a workspace session.

## M40.6.1 SDK extensions

`PUT /connectors/credentials/{connector_id}/{project_id}` provisions or revokes encrypted scoped material for reviewed adapters. A successful request returns only its scoped reference. Use the instance's GET health route to verify current connectivity and obtain a check timestamp and freshness window.

The same SDK invoke route accepts `local-agent.workspace.patch` with the prepared execution workspace, exact edits, and explicit mode. It returns the pending operation digest. An owner approves it through the existing device operation approval endpoint. Later exact SDK requests return that operation's current or verified outcome.
