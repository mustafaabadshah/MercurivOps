# GitHub Actions Integration (M50)

## Workflow Discovery, Logs & Effect Classification
- **Discovery**: `github.actions.workflows.list`, `github.actions.runs.list`, and `github.actions.jobs.list` inspect actual workflows, runs, attempts, jobs, and conclusions.
- **Bounded Redacted Logs**: `redact_ci_logs` (`github.actions.logs.read`) redacts credential patterns via `github.CREDENTIAL`, strips unsafe control characters, truncates to `max_bytes`, and attaches `untrusted_data_notice`.
- **Effect Classification**: `classify_workflow_effects` inspects workflow YAML for `deployment_or_infra_mutation`, `package_or_container_publication`, `pull_request_target_with_checkout`, `write_all_permissions`, and `untrusted_event_shell_interpolation`. Consequential/deployment workflows are blocked from dispatch in M50.
- **Failure Triage**: `triage_workflow_failure` separates `observed_error`, `inferred_explanation`, `confirmed_root_cause` (`None` until a verified subsequent run passes), and `proposed_repair_files`.
- **Run Correlation**: `control_workflow(action="dispatch")` preserves `ambiguous_runs` and enters `RECONCILIATION_REQUIRED` when multiple runs match.
