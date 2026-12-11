# Repository Intelligence Evaluation (M37)

**Suite:** `tests/test_m37_engineering_intelligence.py::test_m37_12_fixture_intelligence_evaluation`  
**Artifact:** `artifacts/m37/retrieval_evaluation.json`

## 1. Evaluation Coverage (12 Repository Fixtures)
The M37 evaluation harness tests `IncrementalProjectIndexer`, `build_engineering_graph`, `run_consistency_checks`, and `hybrid_search` across 12 representative repository fixtures:
1. `fastapi_postgres`: FastAPI + SQLAlchemy + Dockerfile (checks service/DB graph + search for `fastapi`)
2. `nextjs_web`: Next.js `package.json` + TSX page
3. `port_mismatch`: `Dockerfile` (`EXPOSE 8000`) vs `docker-compose.yml` (`9000:9000`) -> `port_mismatch`
4. `missing_dockerfile`: `docker-compose.yml` referencing missing `Dockerfile.prod` -> `compose_missing_dockerfile`
5. `missing_npm_test`: CI running `npm test` without `test` script in `package.json` -> `missing_npm_script`
6. `py_version_drift`: `Dockerfile` (`python:3.10`) vs CI (`python-version: '3.12'`) -> `python_version_mismatch`
7. `terraform_ecs`: Terraform `aws_ecs_cluster` resource parsing and search
8. `k8s_deploy`: Kubernetes `Deployment` manifest kind indexing and search
9. `redis_worker`: Python worker with `redis` import and `run_job` AST symbol search
10. `gitlab_ci_repo`: `.gitlab-ci.yml` CI engine detection
11. `ci_missing_df`: CI `docker build -f Dockerfile.api` with missing Dockerfile -> `ci_missing_dockerfile`
12. `pytest_suite`: Test linkage (`TESTED_BY`) and symbol search (`core_fn`)

## 2. Result Summary
- **Fixtures passed:** `12 / 12` (verified in `artifacts/m37/retrieval_evaluation.json`)
- **Note on scope:** These are deterministic synthetic repository fixtures verifying static indexing, graph edges, consistency rules, and retrieval ranking—not live cloud deployments.
