# Project Onboarding Contract (M34)

- **Conversational Entry:** Users can paste a GitHub URL directly into `POST /workspaces/{workspace_id}/chat` or call `POST /workspaces/{workspace_id}/projects/onboard-url`.
- **URL Validation (`foundation/v3/url_onboarding.py`):** Accepts `github.com/<owner>/<repo>` (HTTPS or scheme-less normalized to HTTPS), strips trailing `/` and `.git`, rejects embedded credentials, rejects non-root `/issues`, `/pull`, `/actions`, `/settings` URLs, and blocks non-global/private/loopback/IPv4-mapped IPv6 addresses.
- **Provider Separation:** Public GitHub repositories onboard into `Project` + `ProjectSourceRecord` (`T3`); private GitHub repos return `authorization_required`; GitLab/Bitbucket return `connector_required` (`T1`).
