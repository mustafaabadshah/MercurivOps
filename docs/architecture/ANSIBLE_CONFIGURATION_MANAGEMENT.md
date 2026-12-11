# Ansible Configuration Management Contract (M56)

- **Inventory & Host Trust (`validate_ansible_inventory`):** Rejects wildcard `all`/`*` targets and binds every target host to an active, host-key-pinned `SshConnectionRecord` (`SshHostIdentity`).
- **Playbook Security (`audit_ansible_playbook`):** Allows reviewed safe modules (`SAFE_ANSIBLE_MODULES`); blocks `shell`, `command`, `raw`, `script`, `expect`, `become: true`, `check_mode: false`, and `delegate_to`.
- **Controller Boundary (`LiveAnsibleCliAdapter`):** Explicitly rejects native Windows control nodes (`os.name == "nt"`), requiring an authorized Linux SSH/Local Agent controller.
- **Per-Host Verification:** Records per-host status and read-back SHA-256 digests; partial multi-host failure yields `RECONCILIATION_REQUIRED`.
