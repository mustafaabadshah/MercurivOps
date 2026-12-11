# Tool Supply-Chain Security (M54)

- **Provenance Distinction:** `ProvenanceStatus` separates `PUBLISHER_SIGNATURE_VERIFIED`, `OFFICIAL_METADATA_HASH_MATCHED`, `TRANSPORT_AUTHENTICATED`, `INTEGRITY_UNKNOWN`, and `PROVENANCE_UNKNOWN`. Unresolved provenance (`INTEGRITY_UNKNOWN` / `PROVENANCE_UNKNOWN`) is blocked at proposal time.
- **Download & Archive Containment (`foundation/v3/tool_installation.py`):**
  - `validate_download_source`: HTTPS required in production; blocks embedded credentials, private/loopback/metadata IPs.
  - `stage_and_verify_archive`: verifies SHA-256 BEFORE unpacking; blocks Zip Slip (`..` / absolute paths), symlink entries (`S_ISLNK`), and archive bombs (`max_uncompressed_bytes`).
- **Device & Privilege Boundaries:** Tool installation requires an active enrolled Local Agent `EnrolledDevice` matching `proposal.device_id`, owner approval bound to canonical `proposal.digest`, and blocks `admin` elevation.
- **WinGet Guardrails:** `WinGetAdapter` validates package IDs/versions, enforces `--exact --scope user --accept-source-agreements`, and never permits `--ignore-security-hash` or `shell=True`.
