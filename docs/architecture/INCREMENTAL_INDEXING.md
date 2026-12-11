# Incremental Project Indexing (M37)

**Status:** Implemented (`foundation/v3/incremental_indexer.py`)  
**Scope:** Revision-aware, content-hashed incremental indexing and safe static parsing.

## 1. Incremental Diffing Design
`IncrementalProjectIndexer.index(docs, *, project_id, workspace_id, revision="HEAD", dirty_tree=False, prior_snapshot=None)` computes SHA-256 digests over bounded file contents (`max_files=500`, `max_file_bytes=65536`):
- **Unchanged files**: When `path` exists in `prior_snapshot.files` and `sha256` matches, the prior `FileRecord` is reused directly (`reused` counter incremented, zero re-parsing).
- **Added / Modified files**: Parsed into structured `FileRecord` entries (`reparsed` counter incremented).
- **Removed files**: Omitted from `next_files` and counted in `stats["removed"]`.

## 2. Safe Static Parsers
- **Python (`ast`)**: Safely parses modules without executing code, extracting `class`/`function` symbols, imports, FastAPI route decorators, `port` hints, and `os.getenv` / `os.environ.get` variable names.
- **JavaScript / TypeScript & `package.json`**: Extracts `dependencies`, `devDependencies`, and `scripts`.
- **Containers & Compose**: Parses `Dockerfile*` `FROM` base images and `EXPOSE` ports; parses `docker-compose*.yml` services, ports, and `dockerfile:` references.
- **CI / IaC / Kubernetes**: Parses GitHub Actions (`uses`, `npm` scripts, `python-version`, `-f *Dockerfile*`), `Jenkinsfile` stages, `.gitlab-ci.yml`, `.tf`/`.tofu` `resource`/`provider` blocks, and Kubernetes `Deployment`/`Service` kinds, images, and ports.

## 3. Exclusion & Size Bounds
Excluded directories (`node_modules`, `.venv`, `.venv-agent`, `__pycache__`, `.next`, `.git`) and sensitive files (`.env`, `.env.*`, `id_rsa`, `id_ed25519`, `credentials.json`, `*.pem`, `*.key`, `*.pfx`, `*.p12`) are skipped before indexing.
