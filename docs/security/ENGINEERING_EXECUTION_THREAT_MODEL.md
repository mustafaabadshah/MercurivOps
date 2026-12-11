# Engineering Execution Threat Model & Controls (M36)

- **Capability Separation:** `READ_PROJECT` grants cannot queue or execute `create_exec_workspace`, `apply_patch`, or `run_command` (`403` at control plane + `LocalGrantError` on Local Agent).
- **Durable Operation Deduplication:** `LocalAgentClient` persists completed operation outcomes in SQLite (`local_agent_ops`) so restarts never re-apply patches or commands.
- **Executable & Env Hardening:** `shutil.which` strips `.` / relative `PATH` entries; subprocesses strip `OPENAI_*`, `GROQ_*`, `DEEPSEEK_*`, `GEMINI_*`, `OPENROUTER_*`, `ARK_*`, `OMNIROUTE_*`, `MERCURIVOPS_*`, `GITHUB_*`.
- **Untrusted Code Limitation:** Running `pytest` / `npm test` executes project-supplied code; M36 restricts execution to trusted disposable/approved workspaces and documents OS-level container/VM sandboxing for untrusted code in future milestones.
