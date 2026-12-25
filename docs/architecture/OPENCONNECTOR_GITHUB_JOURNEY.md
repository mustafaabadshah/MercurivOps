# Governed GitHub journey through Open Connector

Decision (2026-12-25): Open Connector is the only GitHub integration for this journey.
Decision (2026-12-26): the sign-in uses the owner's own private GitHub App,
`mercurivops-governed-dev`, through an unmanaged `github.oauth2` auth config.
Status: one live branch, commit and pull request ran on a staging repository (below).
Architecture and security review are pending.

## Live read-only checks (2026-12-26, cloud service)

- Confirmed: the connection record carries `userId`, `status`, `toolkitSlug`,
  `authMethodId` and `authConfigId`.
- Confirmed: the proxy accepts `userId` and returns `{status, headers, data}` (`GET /rate_limit`).
- Confirmed: a wrong user or a dropped connection is refused with HTTP 404
  `connection_not_found`.
- The older auth config and connections are classic OAuth with `repo` scope. The code
  refuses them for governed access.

## Which sign-ins the code accepts

The connection must be active, belong to the user and come from the configured auth config.
Then either it is `github.app`, or it is `github.oauth2` with no granted scopes and GitHub
answers `GET /user/installations` for it. GitHub gives that answer to GitHub App user tokens
only; live, the classic token got 403. This check needs security review.

## What the code does

With `INTEGRATION_PROVIDER=openconnector`, project GitHub routes use
`OpenConnectorBroker.github_engine`, with no fallback to a direct GitHub client.

| Operation | How |
| --- | --- |
| Create branch, commit files, open pull request | `GitHubExecutionEngine` (approval, one-time lease, receipt, read-back) over the connection proxy |
| CI result | `OpenConnectorBroker.read_github_ci_status`: check runs and commit statuses for one full head SHA |
| Actions runs and jobs | Connection proxy reads |
| Job logs, workflow dispatch, rerun, cancel | `UnsupportedBrokerCapabilityError` (HTTP 501) |

Each write requires the approved repository, target branch, base SHA and files, a base
branch that still points at that SHA, and the repository owner-of-grant's active
connection made with the configured auth config.

`read_github_ci_status` has no HTTP route yet. The existing verification route reads
Actions runs filtered by head SHA.

## Live result (2026-12-26)

- The App is private and installed with access to `mustafaabadshah/mercurivops-p3l-staging`
  only. Auth config `ac_pfwn7wbgBHL0wzF6yiXHn`, connection `conn_4J3iK4I8hjYX3KKtLAKjX`, active.
- Through `OpenConnectorBroker`: found the repository and its installation, read CI status
  (the head commit's `test` check had failed) and built the write engine.
- Permissions: metadata, actions, checks, statuses read; contents and pull requests write.

### Live write (authorized by the owner, 2026-12-26)

Run through the app's routes (register, propose, approve, execute) with the real broker, in
a throwaway local database with a throwaway workspace owner.

- Branch `mercurivops/live-check` from `5a4517062dc5571a7136abdc2176455f981151a3`, commit
  `b3f5b5c124768a2ee54b65aa4bbc92b5ea3ba42e`, one file, pull request
  [#1](https://github.com/mustafaabadshah/mercurivops-p3l-staging/pull/1). Not merged.
- All three operations ended `SUCCEEDED` and verified by read-back. The diff was also
  checked on github.com.
- CI on the new commit: `failure`. The `test` check also fails on the base commit;
  GitGuardian passed.
- The first sign-in for the throwaway user failed with no reason; a second link worked.

### What did not work

- openconnector.dev's managed App (`github.app`) is private, so no one else can install it.
- `github.app` with this App's own credentials ended in status `error` every time, including
  a fresh install. Open Connector gives no reason.
- Updating an auth config's secret does not appear to work; create a new config instead.
- The cloud callback URL is `https://api.openconnector.dev/api/v1/connectors/github/callback`.
  Turn wildcard matching off.
- The console's project for this key is "Production", not "Personal".
- Unused configs to delete: `ac_y0tuN0P4qnuuATe5aZkzL`, `ac_J04ITO0vBt-OLIOT10xrt`,
  `ac_5dJUZMUJCujEHEEr4Msvl`.

## Two products share the name

- **openconnector.dev** (what this code calls: `/api/v1`, `x-api-key`). Its GitHub page
  lists "GitHub App (Managed App)" as an OAuth sign-in. A bring-your-own GitHub App with
  app ID, private key and installation ID is not documented.
  [GitHub toolkit](https://openconnector.dev/docs/tools/github),
  [proxy](https://openconnector.dev/docs/api-reference/connections/proxy),
  [connections](https://openconnector.dev/docs/api-reference/connections/getConnection)
- **OOMOL OpenConnector** (`/v1`, Bearer tokens). It does accept app ID, installation ID
  and private key.
  [definition](https://github.com/oomol-lab/open-connector/blob/main/src/providers/github/definition.ts).
  This code does not support it.

## Tokens and hosting (openconnector.dev)

GitHub credentials stay in Open Connector, encrypted with AES-256-GCM
([credential vault](https://openconnector.dev/docs/security/credential-vault)).
MercurivOps holds only the project key. Self-hosting is documented and needs PostgreSQL
and `CONNECTOR_ENCRYPTION_KEY`
([self-hosting](https://openconnector.dev/docs/self-hosting)). Losing that key makes
stored credentials unreadable.

## Setup steps

1. Register a private GitHub App: callback URL as above, wildcard matching off, webhook off.
   Permissions: Metadata read, Contents write, Pull requests write, Actions read, Checks
   read, Commit statuses read. Add Workflows write only for `.github/workflows/` changes.
2. Install it on the one target repository only.
3. Create an unmanaged `github.oauth2` auth config with the App's client ID and a client
   secret. Enter the secret only in Open Connector or a local hidden input.
4. Create a project key allowed to execute tools (`tool:execute`).
5. Set `INTEGRATION_PROVIDER=openconnector`, `OPEN_CONNECTOR_BASE_URL`,
   `OPEN_CONNECTOR_PROJECT_KEY` and `OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID`.
6. Connect GitHub from MercurivOps as a workspace owner, then register the repository as
   described below.

## Registering the repository

A workspace owner calls
`POST /workspaces/{workspace_id}/integrations/openconnector/github/repositories` with
`{"full_name": "owner/name"}`. It confirms through their connection that the GitHub App is
installed on that repository, and records the default branch head. Calling it again moves
the grant to the current head; proposals are bound to that commit.

Not built: a UI for this call, and full file indexing through Open Connector. The grant is
left marked as needing indexing, and the existing index route still uses direct GitHub.

## Needs live verification

- The sign-in still works after the App's 8-hour user token expires (refresh).
- Denial cases (revoked connection, stale base) against the live service.
- Branch names or paths that need percent-encoding.
