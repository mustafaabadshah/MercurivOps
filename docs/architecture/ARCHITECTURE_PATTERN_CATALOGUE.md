# Architecture Pattern Catalogue (`m43.patterns.v1`)

Defined in `build_default_pattern_registry()` in [architecture_engine.py](file:///e:/MM%20Office/MercurivOps/foundation/v3/architecture_engine.py). New reviewed patterns register via `ArchitecturePatternRegistry.register(pattern, builder)` without modifying the core generator.

| Pattern ID | Family | Topology | Supported | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `single_vps_compose` | `single_vps_containerized` | `single_vps` | Yes | Preserves existing VPS/DB/Compose configs when present. |
| `single_vps_native` | `single_vps_native` | `single_vps` | Yes | Native services + Nginx reverse proxy without Docker/K8s. |
| `static_frontend_hosting` | `static_frontend` | `static_hosting` | Yes | Frontend-only static hosting without unnecessary DB/K8s. |
| `split_frontend_backend` | `split_managed_hosting` | `split_managed` | Yes | Split managed frontend + backend; rejected under `$0` new-cost cap or `require_vps`. |
| `kubernetes_gitops` | `kubernetes_gitops` | `kubernetes_cluster` | Yes | Declarative Kubernetes + Argo CD; rejected if Kubernetes is prohibited. |
| `serverless_api` | `serverless` | `serverless` | No | Explicitly marked `supported=False` and counted in `patterns_unsupported`. |
