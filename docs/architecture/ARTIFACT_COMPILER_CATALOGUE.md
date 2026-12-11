# Artifact Compiler Catalogue

`ArtifactCompilerRegistry` (`build_default_compiler_registry()` in `foundation/v3/artifact_compiler.py`) registers reviewed, extensible compiler definitions:

| Compiler ID | Target Technology | Output Path(s) | Support Status | Maturity Ceiling |
| --- | --- | --- | --- | --- |
| `gha_workflow_compiler` | `github_actions` | `.github/workflows/ci.yml` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `jenkins_pipeline_compiler` | `jenkins` | `Jenkinsfile` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `gitlab_ci_compiler` | `gitlab_ci` | `.gitlab-ci.yml` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `dockerfile_compiler` | `docker` | `Dockerfile` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `docker_compose_compiler` | `docker_compose` | `docker-compose.yml` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `systemd_nginx_compiler` | `systemd_nginx` | `deploy/systemd/*.service`, `deploy/nginx/*.conf` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `kubernetes_manifest_compiler` | `kubernetes` | `k8s/deployment.yaml`, `k8s/service.yaml` | Supported (when allowed) | `A4_SEMANTICALLY_VALIDATED` |
| `runbook_compiler` | `deployment_runbook` | `docs/DEPLOYMENT_RUNBOOK.md` | Supported | `A4_SEMANTICALLY_VALIDATED` |
| `tekton_compiler` | `tekton` | — | `UNSUPPORTED` | `A0_UNSUPPORTED` |

Additional compilers can be registered via `ArtifactCompilerRegistry.register(...)` without modifying core orchestration.
