# M34 Source & Filesystem Security Validation

- **Source & URL Boundaries:** Blocks `http://`, embedded credentials (`user:pass@`), non-global/loopback/IPv4-mapped IPv6 addresses, and non-root GitHub issue/PR URLs.
- **Local Directory Sandbox (`foundation/v3/local_agent.py`):** Enforces `DeviceIdentity`, `DirectoryGrant` expiry/revocation, cross-workspace isolation, `emergency_halt`, `os.path.realpath` containment, parent-traversal/absolute/UNC path rejection, symlink blocking, and `.env`/`.pem`/`.key` exclusion.
- **Governance & Cost Safety:** Read-only `ask` mode blocks mutations (`allow_mutation=False`); `Decimal` cost engine rejects negative usage and cross-currency summation (`ValueError`).
