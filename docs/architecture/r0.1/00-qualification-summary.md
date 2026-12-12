# R0.1 qualification

Verdict R0_1_LOCAL_QUALIFICATION_PARTIAL_EXTERNAL_GATES_OPEN. Architecture v4 follows targeted consolidation. MercurivOps retains software engineering, DevOps, security, cloud, SRE, DataOps and MLOps as its product scope. GitHub CI is a first qualification journey.

Started at adfd52d36c89ec74d1a9d212e0ab14a32ed8ee89 with the same 24 uncommitted files recorded in R0. SHA-256 comparison confirmed their contents. Dedicated checkpoint ea7ad7e contains those Connectors/chat changes. Separate commit 7a1d88c contains the R0 audit. Both are local on codex/product-recovery. No remote is configured.

Two controlled separate-process cases failed before the checkpoint fix because a stale saver accepted a foreign workspace's persisted thread on bind and on resume. The fix rechecks the persisted owner and makes binding transactional. It does not make same-workspace checkpoint caches coherent. A diagnostic also confirms a claimed Mage operation is absent from both normal and reconciliation scans. Resolving that crash window requires the shared operation contract.

Screenshot review confirmed floating review controls covered content. The narrow fix places the composer and review notice in document flow, removes competing repeated notification links while a notice is visible, and nests patch IDs under Technical details. HTML remains escaped. Provider logo assets are unavailable in the repo, so acquisition and license review remain pending.

[Verification and gates](09-verification-and-open-gates.md) · [Findings](findings.json)

Graph model construction now fails explicitly for unsupported providers or missing credentials. Whole-run accounting still requires durable state.

Final client checks passed: TypeScript/build, corrected controlled geometry journey, eight workspace fixture tests and the rebuilt Windows lifecycle. Whole-run budgets, stale Mage claim recovery, PostgreSQL durability and external gates remain open.

Final affected backend regression exit 0, **79 passed, zero skips**, in 276.83 seconds. This run includes the new ownership/model tests, lifecycle/reliability, Azure mutations, Mage worker, two-tenant sharing, native session and account authorization checks. Runtime and UX fixes are committed at 80f154c. The original 24 files were checkpointed at ea7ad7e and R0 at 7a1d88c.
