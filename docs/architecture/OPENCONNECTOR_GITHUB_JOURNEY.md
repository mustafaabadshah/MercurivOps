# Governed GitHub journey through Open Connector

Decision (2026-12-25): Open Connector is the only GitHub integration for this journey.
Decision (2026-12-26): the sign-in is openconnector.dev's managed GitHub App, not a
bring-your-own App.
Status: implemented and checked against a fake transport. **No write has run against live
Open Connector or GitHub.** Architecture and security review are pending.

## Live read-only checks (2026-12-26, cloud service)

- Confirmed: the connection record carries `userId`, `status`, `toolkitSlug`,
  `authMethodId` and `authConfigId`.
- Confirmed: the proxy accepts `userId` and returns `{status, headers, data}` (`GET /rate_limit`).
- Confirmed: a wrong user or a dropped connection is refused with HTTP 404
  `connection_not_found`.
- The managed GitHub App is offered as auth method `github.app`.
- The existing auth config and connections use `github.oauth2` (classic OAuth, `repo` scope).
  The code refuses these for governed access.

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

## Blocker: the managed App is private (2026-12-26)

Signing in through a managed `github.app` config on the cloud service ended at GitHub's
"OpenConnector.dev is a private GitHub App." GitHub lets only the owning account install a
private App
([visibility](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/making-a-github-app-public-or-private)).
The connection stayed `pending`.

The server's `github.app` method also accepts your own App's slug, client ID and client
secret (seen in `GET /api/v1/toolkits/github`; no private key). The docs do not describe
this.

## Own GitHub App (live, 2026-12-26, not yet connected)

- Registered a private App, `mercurivops-governed-dev`, installed with access to
  `mustafaabadshah/mercurivops-p3l-staging` only. The unmanaged auth config in use is
  `ac_5dJUZMUJCujEHEEr4Msvl`; GitHub accepted its client secret before it was stored.
- The cloud callback URL is `https://api.openconnector.dev/api/v1/connectors/github/callback`.
  `/api/v1/oauth/callback` returns 404. Turn wildcard matching off.
- An already installed App opens its settings page instead of returning to the callback.
  Authorize-only sign-ins (no `installation_id`) end with connection status `error`.
- A fresh install with the verified secret also failed (2026-12-26,
  `conn_tjbUw-WfN2beCQa2Rran0`, status `error`). Retrying is unlikely to help. GitHub
  shows that secret as used, but the pre-store check also presents it, so it is unknown
  whether Open Connector reached the token exchange.
- Not tested: an unmanaged `github.oauth2` config using this App's client ID. The code
  requires `github.app`, so it would need a reviewed change. Otherwise report the failure
  to Open Connector.
- Open Connector gives no reason for the failure, and its audit log records only
  `connect_link.created` and `connector.initiate`. The console's project for this key is
  "Production", not "Personal".
- Updating an auth config's secret does not appear to work; create a new config instead.
- Unused configs to delete later: `ac_y0tuN0P4qnuuATe5aZkzL`, `ac_J04ITO0vBt-OLIOT10xrt`.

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

## Setup steps (the user does these; nothing was registered or installed)

1. Pick the cloud service or a self-hosted server.
2. Create a GitHub auth config with the method **GitHub App (Managed App)**, `github.app`.
   An existing `github.oauth2` config does not count.
3. Check the permissions GitHub shows for the App. Needed: Metadata read, Contents write,
   Pull requests write, Actions read, Checks read, Commit statuses read. Add Workflows
   write only if changes touch `.github/workflows/`. A managed App's permissions cannot be
   edited by you; if one is missing, stop there.
4. Install the App on the one target repository only.
5. Create a project key allowed to execute tools (`tool:execute`).
6. Set `INTEGRATION_PROVIDER=openconnector`, `OPEN_CONNECTOR_BASE_URL`,
   `OPEN_CONNECTOR_PROJECT_KEY` and `OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID`.
7. Connect GitHub from MercurivOps as a workspace owner, then register the repository as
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

- A `github.app` auth config can be created and its sign-in returns the permissions above.
- Check runs are readable with that sign-in.
- `/user/installations` and its repository list are readable with that sign-in.
- The proxy accepts `POST` and `PATCH`, and reports GitHub errors in `status`.
- Percent-encoded branch names and paths are not encoded twice.
- One approved branch, commit and pull request on a disposable repository, then its CI
  result. This needs the user's explicit authorization.
