# Local Agent Threat Model & Controls (M35)

- **Enrollment Replay / Cross-Workspace:** Single-use atomic `consumed_at` update (`409` on replay) + `workspace_id` check (`401` on mismatch).
- **Session Credential Security:** Stored hashed (`SHA-256`), transmitted only in `Authorization: Bearer` header (never URL query strings), verified with `hmac.compare_digest`.
- **Filesystem Containment:** Local Agent independently enforces `LocalDirectorySandbox` (`os.path.realpath`, traversal/absolute/UNC/symlink blocking, `.env`/`.pem`/`.key` exclusion, `65,536`-byte cap).
- **Emergency Halt & Revocation:** `emergency_halt`, device revocation (`401`), and grant revocation (`409`) block queueing, dispatch, and local execution.
