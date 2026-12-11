# Phase 1 engineering foundation

Run the new control plane and browser app alongside the original loopback prototype. The new API defaults to a separate SQLite database for a local trial. PostgreSQL uses the same SQLAlchemy schema.

## Local trial

From the repository root in one PowerShell terminal:

```powershell
python -m pip install -r requirements-api.txt
python -m uvicorn foundation.app:app --host 127.0.0.1 --port 8100 --no-access-log
```

In a second terminal:

```powershell
Set-Location apps/web
npm ci
npm run dev
```

Open http://127.0.0.1:3000 using that exact host for credentials and origin validation. Create a local account with a password of at least 12 characters, create a workspace, and send a question. With no model or repository configured, chat streams local guidance. Sign out, sign in with a second account, and confirm the first account's workspace is absent. Local email accounts use email and password. Email ownership verification, account recovery and organization invitations require later integration.

For PostgreSQL, set `MERCURIVOPS_POSTGRES_PASSWORD`, then start `docker compose -f compose.phase1.yml up -d`. Set `MERCURIVOPS_DATABASE` to the corresponding `postgresql+psycopg://mercurivops:<url-encoded-password>@127.0.0.1:55432/mercurivops` URL before starting the API. Initial tables are created on startup in an empty development database. Versioned schema upgrades are pending.

## GitHub App

Use a GitHub App with Metadata and Contents read access. Set the OAuth callback to `http://127.0.0.1:8100/auth/github/callback`. Configure these server environment variables:

| Variable | Value |
| --- | --- |
| `MERCURIVOPS_PUBLIC_API` | API origin used in the OAuth callback |
| `GITHUB_APP_CLIENT_ID` | GitHub App client ID |
| `GITHUB_APP_CLIENT_SECRET` | GitHub App client secret |
| `GITHUB_APP_PRIVATE_KEY_FILE` | Absolute path to the private key outside the workspace |
| `GITHUB_WEBHOOK_SECRET` | Shared webhook signing secret |
| `MERCURIVOPS_ENCRYPTION_KEY` | Stable Fernet key from a trusted secret store |

Generate a local Fernet key with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. Store it outside source control and keep the same value across restarts. The GitHub sign-in creates a distinct identity keyed by the GitHub user ID, so create your repository workspace after GitHub sign-in.

Install the App on a staging repository, sign in with GitHub, create a workspace, list available repositories, connect one and refresh its index. Then ask about its CI. The UI shows links pinned to the indexed commit. The scanner reads bounded text from the default branch, favors workflows and manifests, reuses unchanged blobs, and skips unsupported or credential-like files. Retrieval currently uses keywords and path ranking. AST relationships, semantic retrieval and background indexing remain pending. Push webhooks invalidate the index and the user refreshes it explicitly.

For live webhook delivery, route the GitHub App to a reachable HTTPS endpoint ending in `/webhooks/github`. Subscribe to push and installation repository events as applicable. Keep the API and web origins explicitly configured if testing away from loopback. See [GitHub App installation endpoints](https://docs.github.com/en/rest/apps/installations) for installation and user grants.

## Streaming model and BYOK

In a workspace, open **Model connection**, select a provider, and enter an exact model ID from that provider. Paste a workspace key or use the server key. Workspace keys are encrypted and stored separately for each provider. Existing OpenAI keys remain available. The selected provider receives the question, recent general-chat context, and any selected repository excerpts. **Local evidence** requires no key.

| Provider | Server key variable | Default model variable |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | `MERCURIVOPS_OPENAI_MODEL` |
| Groq | `GROQ_API_KEY` | `MERCURIVOPS_GROQ_MODEL` |
| Google Gemini | `GEMINI_API_KEY` | `MERCURIVOPS_GEMINI_MODEL` |
| OpenRouter | `OPENROUTER_API_KEY` | `MERCURIVOPS_OPENROUTER_MODEL` |
| BytePlus Seed / ModelArk | `ARK_API_KEY` | `MERCURIVOPS_SEED_MODEL` |
| DeepSeek | `DEEPSEEK_API_KEY` | `MERCURIVOPS_DEEPSEEK_MODEL` |
| Mistral | `MISTRAL_API_KEY` | `MERCURIVOPS_MISTRAL_MODEL` |
| Custom compatible service | `MERCURIVOPS_CUSTOM_API_KEY` | `MERCURIVOPS_CUSTOM_MODEL` |

To enable the custom option, the server administrator sets `MERCURIVOPS_CUSTOM_CHAT_ENDPOINT` to a trusted HTTPS Chat Completions endpoint, including the full path. It must accept Bearer authentication and return OpenAI-compatible text streaming events. The endpoint is server-controlled. Provider keys and model IDs depend on account access.

On Windows, the default loopback app with local SQLite creates a local encryption key file restricted to the current Windows account on the first key save. Keep the file private, preserve it with the local database, and run the app under the same Windows account. If you configured an explicit `MERCURIVOPS_ENCRYPTION_KEY` before, continue to use the same value for existing credentials. Other deployment configurations require an explicit encryption key.

## Acceptance status

| Milestone | Implementation and validation |
| --- | --- |
| M00 | Product and architecture contracts prepared. Review and Git initialization pending. |
| M01 | FastAPI and Next.js source, local setup and CI workflow. Remote CI requires a Git checkout and push. |
| M02 | Email and GitHub identity, scoped sessions, organization/workspace checks and owner-only configuration. Automated local isolation tests cover cross-workspace and cross-organization access. |
| M03 | GitHub App OAuth, installation and user grant checks, scoped read tokens, signed replay-safe webhooks. Local tests mock GitHub. Live installation and webhook delivery require staging credentials. |
| M04 | Commit-aware, bounded repository indexing and evidence links. Tests cover cached blobs and webhook invalidation using fixtures. |
| M05 | Local and OpenAI streaming adapters, encrypted workspace BYOK and persistent chat. Mocked provider tests cover streaming and credential selection. Live model validation requires a provider key. |

Local checks on December 4, 2026 passed for the Next.js production build, TypeScript, Ruff, and five Python tests. The PostgreSQL test was skipped because a local test database was unavailable. The CI configuration includes a PostgreSQL service for that check.

## Phase 1 follow-up review

| Gate | Finding and disposition |
| --- | --- |
| M00 | Architecture decisions and threat model remain subject to review. The workspace has no writable Git metadata. |
| M01 | The local build and CI definition exist. Remote CI and versioned schema upgrades still require validation and implementation respectively. |
| M02 | Workspace and organization checks have local coverage. Repository reads depend on the current GitHub grant. Email ownership verification, account recovery, invitation flows, and production authentication abuse controls remain open. |
| M03 | OAuth, repository grants and webhook delivery use fixtures in tests. Live staging installation, credential expiry behavior and webhook delivery remain unverified. |
| M04 | Python AST definition names now improve ranking. Repository chat streams the current snapshot only to the model and retains prior messages for display. Commit-tagged conversation memory, semantic retrieval, additional language parsers and background indexing remain open. |
| M05 | Workspace model keys require an explicit remove action in the UI. Streaming and encryption have fixture coverage. Live OpenAI, model-provider diversification, and managed credential rotation remain open. |
