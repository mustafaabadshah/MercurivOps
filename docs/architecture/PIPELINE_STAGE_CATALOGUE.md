# Pipeline Stage Strategy Catalogue (`m44.stages.v1`)

Defined in `build_default_stage_registry()` in [pipeline_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/pipeline_engine.py). New reviewed strategies register via `PipelineStageRegistry.register(strategy)` without modifying the core enumerator.

| Role | Registered Strategies |
| :--- | :--- |
| `ci_engine` | `ci_github_actions`, `ci_jenkins`, `ci_gitlab`, `ci_tekton` |
| `runner` | `runner_hosted_linux`, `runner_self_hosted`, `runner_jenkins_agent` |
| `build` | `build_app_bundle` |
| `packaging` | `pkg_container_image`, `pkg_source_archive` |
| `deploy` | `deploy_ssh_native`, `deploy_docker_compose`, `deploy_k8s_gitops`, `deploy_static_cdn`, `deploy_managed_paas` |
| `verify` | `verify_health_smoke` |
