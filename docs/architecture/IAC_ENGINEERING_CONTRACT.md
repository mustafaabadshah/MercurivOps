# IaC Engineering Contract (M56)

- **Separate Engines:** `IacEngineKind = Literal["terraform", "opentofu"]` preserves Terraform and OpenTofu as distinct engine identities (no silent substitution).
- **Plan/Apply Separation:** `POST /projects/{pid}/iac/plan` generates a protected saved plan + SHA-256 + structured create/update/delete/replace summary + risk/cost fields (`cost_unknown: true` when unpriced). `POST .../execute` applies ONLY an exact owner-approved saved plan, verifying `config_digest`, `state_serial_at_plan`, and active `EnrolledDevice` (when no harness is injected).
- **Crash Reconciliation:** `POST /projects/{pid}/operations/{op_id}/reconcile` (`provider="iac"`) inspects state serial progression to transition stuck `EXECUTING` operations to `SUCCEEDED` or `RECONCILIATION_REQUIRED`.
