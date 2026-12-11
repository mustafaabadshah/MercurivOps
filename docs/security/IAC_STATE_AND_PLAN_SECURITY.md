# IaC State, Plan & Provenance Security (M56)

- **Provenance Security Correction (`evaluate_tool_provenance`):** A bare 64-hex SHA-256 digest NEVER yields `OFFICIAL_METADATA_HASH_MATCHED`; it is classified as `SUPPLIED_DIGEST_UNVERIFIED_ORIGIN` and blocked unless matched against authenticated `OfficialReleaseMetadataEvidence`.
- **IaC Static Audit (`audit_iac_configuration`):** Blocks `provisioner "local-exec"`, `provisioner "remote-exec"`, `data "external"`, and `-lock=false`.
- **State Protection & Locking (`IacStateReference`):** Exposes bounded `lineage`, `serial`, and `resource_count` only; raw state and secrets are never returned to model context or logs. `LiveIacCliAdapter` enforces `-lock=true` and `-input=false`.
- **Destructive Plan Gate:** Plans with `delete_count > 0` or `replace_count > 0` require explicit `allow_destructive: true` owner approval.
