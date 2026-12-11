# Security

The current prototype is for a single local operator on loopback. Its chat and execution records are stored on disk. Restrict access to the workstation and keep tokens and model credentials in the process environment. Avoid placing credentials in chat, pasted logs, repository contents, or reports.

The commercial security model is documented in the [threat model](docs/security/THREAT_MODEL.md), [trust boundaries](docs/security/TRUST_BOUNDARIES.md), and [permissions matrix](docs/security/PERMISSION_MATRIX.md). Those controls are design targets with pending validation.

The private reporting contact is pending. Report suspected issues privately to the workspace owner, with the affected revision, observed behavior and sanitized evidence. Rotate exposed credentials through their issuer.
