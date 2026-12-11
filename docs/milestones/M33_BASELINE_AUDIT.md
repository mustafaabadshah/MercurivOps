# M33 Baseline Audit

**Captured:** `2026-12-04T23:10:20+05:00`

## 1. Repository & Host Baseline
- **Branch:** `master` (no remote, `git diff --check` exit `0`)
- **Host RAM:** `8,008,680 KB` total (`~7.64 GB`), `326,444 KB` free (`~0.31 GB`)
- **`.venv-agent`:** `Python 3.12.3`, `pip check` clean (`No broken requirements found.`)

## 2. Active Services & Runtime Discrepancy
- Port `3000` (`PID 1840`): Next.js `apps/web` (`task-162`)
- Port `8100` (`PID 17208`): `task-824` `uvicorn` launched earlier under global Python (without `deepagents`)
- **Phase B Action:** Replace `task-824` with `.venv-agent\Scripts\python.exe` via `scripts/dev.ps1` while preserving `phase1.sqlite3` and verifying `/health/runtime` + `/ready`.

## 3. GitHub Integration State
- `foundation/github.py` implements **GitHub App** authentication (`jwt()`, `installation_token()`, `write_installation_token()`) + `snapshot()`, `create_branch_and_pr()`, and `verify_pr_and_runs()`.
- `phase1.sqlite3` contains 1 indexed repository (`mustafaabadshah/ResearchRadar`, `installation_id=188967364`), and `~/.mercurivops/github-app.pem` is present locally. No disposable write-authorized lab repository is configured in the environment.
