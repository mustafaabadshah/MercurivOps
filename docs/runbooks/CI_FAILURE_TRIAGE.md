# Runbook: CI Failure Triage (`CI-02`)

1. **Retrieve Run Evidence:** Fetch workflow run status and logs for the target commit SHA (`foundation/phase3_ops.triage_and_fix_ci` or GitHub Actions logs).
2. **Identify Root Cause:** Isolate the failed job, failed step, exit error, and affected file/command.
3. **Classify Evidence:** Distinguish `Verified root cause` (observed log + file line) from `Likely hypothesis` or `Insufficient evidence`.
4. **Propose Fix:** Draft a bounded corrective plan (`draft_governed_plan`) without mutating `main`.
