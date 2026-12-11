# M40.2 security validation

| Finding | Correction |
| --- | --- |
| SDK tokens exceeded stored scope | Exact approved method and route, workspace match and required token capability. Owner management rejects SDK tokens. |
| Remote-only directory grant | Require a locally approved root and separate local execution opt-in. Bind execution workspaces to their originating grant. |
| Inconsistent portable paths and environment inheritance | Common relative-path check for materialization, reads and patches. Syntax checks use isolated Python startup and an allowlisted environment. |
| Project histories mixed in workspace chat | Scope history and model context by project and workspace. Reject multiple context types in a single request. |
| Knowledge graph links lacked workspace checks | Filter links whose evidence belongs to an unauthorized workspace. |
| Rollback falsely reported completion | Return unavailable without changing deployment state. Separate plan cancellation and label old rollback claims unverified. |

Production process isolation, immutable approval on every local operation, token expiration, shared durable checkpoints and external integration security testing remain open.
