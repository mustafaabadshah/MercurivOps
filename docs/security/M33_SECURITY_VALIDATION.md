# M33 Security Validation

- **Concurrent Approval Replay (`test_concurrent_plan_digest_consumption_is_atomic`):** 8 concurrent attempts across 4 worker threads against `SqliteCheckpointSaver.try_consume_plan_digest` yielded `1` success and `7` atomic rejections.
- **Rate-Limit Quota Pause (`test_rate_limit_exhaustion_pauses_gracefully_with_checkpoint`):** Exhausted `429` limits pause cleanly with `interrupted=True, rate_limited=True` without bypassing checkpoints or dropping thread ownership.
- **Tenant Isolation & SSRF & Read-Only Enforcement:** Retained and verified across `test_m31_deep_agents.py` and `test_m32_hardening.py`.
- **GitHub Credential Scope:** GitHub App JWT + short-lived installation token verified read-only (`mustafaabadshah/ResearchRadar`); write operations remain gated behind owner approval + non-expired plan digest + atomic consumption.
