# Research Provider Contract & Registry (M38)

**Status:** Implemented (`foundation/v3/research_engine.py`, `foundation/v3/tech_knowledge.py`)

## 1. Provider-Neutral Interface
All research integrations implement `ResearchProvider` (`capabilities()`, `health()`, `search()`, `fetch()`) and raise typed `SafeFetchError` codes (`AUTHENTICATION_REQUIRED`, `PROVIDER_UNAVAILABLE`, `RATE_LIMITED`, `UNSUPPORTED_CAPABILITY`, `SOURCE_BLOCKED`, `INVALID_REQUEST`, `RETRIEVAL_FAILED`) rather than pretending to support unsupported operations.

## 2. Implemented Lightweight Adapters
- `OfficialDocsProvider` (`official_docs_http`): Direct HTTPS retrieval of authoritative documentation via `SafeFetchGateway` + `extract_safe_document`.
- `GitHubReleaseProvider` (`github_rest_releases`): Public GitHub REST release metadata, distinguishing `LATEST_STABLE` (non-prerelease, non-draft) from `LATEST_AVAILABLE`.
- `PyPIPackageProvider` (`pypi_json_api`): PyPI JSON package metadata (`requires_python`, `yanked`, dependencies, license).
- `NpmRegistryProvider` (`npm_registry_api`): npm registry metadata (`dist-tags`, `engines`, deprecation).
- `OSVAdvisoryProvider` (`osv_dev_api`): Read-only OSV vulnerability lookup with explicit limitation that dependency match does not establish runtime exploitability.
- `ConfigurableSearchProvider` (`configurable_web_search`): Optional Tavily/Brave/SearXNG search with `sanitize_external_query`; fails closed (`AUTHENTICATION_REQUIRED`) when unconfigured.

## 3. Authoritative Source Registry
`build_seed_knowledge_store()` registers 28 official source URLs across Git, GitHub, GitLab, GitHub Actions, Jenkins, GitLab CI, Azure Pipelines, Tekton, Docker, Podman, BuildKit, Terraform, OpenTofu, Ansible, Pulumi, Kubernetes, Helm, Argo CD, Flux, Prometheus, Grafana, OpenTelemetry, Trivy, Gitleaks, Semgrep, OSV, Infracost, and OpenCost. Registry entries start as `known_official_source` and do not imply live verification until retrieved.
