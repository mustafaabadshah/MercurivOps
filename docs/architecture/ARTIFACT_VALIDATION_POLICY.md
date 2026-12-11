# Artifact Validation Policy

Compiled artifacts pass through multi-layer static validation in `foundation/v3/artifact_compiler.py`:

1. **Syntax & Duplicate Key Check**: `_StrictYamlLoader` enforces 256 KB size cap, valid YAML mapping structure, duplicate key rejection, and YAML 1.1 unquoted `on:` normalization for GitHub Actions workflows.
2. **Schema Check**: Required top-level keys are verified per artifact format (e.g., `name`, `on`, `jobs` for GitHub Actions).
3. **Semantic & Preserve-First Check**: Ensures compose/manifest outputs do not provision replacement databases when existing databases are preserved, and verifies prohibited technologies are absent.
4. **Static Security Check (`_validate_security_static`)**:
   - Blocks embedded credential/secret literals (`AKIA...`, `ghp_...`, `sk-...`, `PASSWORD=...`).
   - Blocks `pull_request_target` combined with `actions/checkout`.
   - Blocks direct shell interpolation of untrusted `${{ github.event.* }}`.
   - Blocks `privileged: true` containers and `/var/run/docker.sock` mounts.
   - Blocks floating `:latest` base image tags.
5. **Cross-Artifact & Placeholder Checks**: Verifies cross-artifact consistency and tracks unresolved placeholders explicitly.
6. **Maturity Assignment**: Passing semantic + security validation yields `A4_SEMANTICALLY_VALIDATED`; any validation failure downgrades the artifact to `A1_DRAFT` and sets bundle `status="BLOCKED"`.
