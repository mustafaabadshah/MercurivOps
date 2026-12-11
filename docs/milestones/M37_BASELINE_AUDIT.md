# M37 Baseline Audit & M36 Trust-Boundary Review

**Captured:** `2026-12-05T10:46:01+05:00`

## 1. Baseline
- `master`, `git diff --check` exit `0`, `Python 3.12.3`, `pip check` clean, full configured `ruff check` passes (`0` errors).
- Host RAM: `1,042,704 KB` free (`~0.99 GB`) of `7.64 GB` total.

## 2. M36 Trust-Boundary Hardening
1. **Positive Subprocess Environment (`services/local_agent/terminal_exec.py`):** Replaced inherited blacklist filtering with a minimal positive allowlist (`PATH`, `SYSTEMROOT`, `COMSPEC`, `TEMP`, `TMP`, `HOME`, `USERPROFILE`, `LANG`, `LC_ALL`, `PYTHONUTF8`, `VIRTUAL_ENV`) so database URLs, cloud tokens, proxy secrets, and org-specific env vars are never inherited.
2. **Crash-Window Reconciliation (`foundation/v3/execution_workspace.py`):** Added `reconcile_patch_intent(exec_workspace_id, expected_post_hashes)` returning `SUCCEEDED` only when all target hashes match on disk, or `RECONCILIATION_REQUIRED` when partial/uncertain mutation is detected.
