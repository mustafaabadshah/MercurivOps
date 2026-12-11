# Unified Comparative Engineering Explorer (M48)

## Overview

M48 integrates M42 requirements, M43 architecture candidates, M44 pipeline DAGs, M45 compatibility & ranking, M46 compiled artifact bundles, and M47 pricing & cost estimates inside `foundation/v3/comparative_explorer.py`, surfaced in the chat-first workspace via `<EngineeringExplorer>` (`apps/web/components/workspace/engineering-explorer.tsx`).

## Key Architecture Decisions

1. **No Duplicate Engines**: M48 consumes authoritative persisted outputs from M42–M47 and delegates re-ranking (`rerank_evaluation`), scenario recalculation (`estimate_candidate_cost`), and financial compatibility (`apply_financial_evidence_to_evaluation`) to existing engines.
2. **Canonical Alternative Identity**: Every `ComparisonAlternative` binds `(candidate_id, architecture_candidate_id, architecture_fingerprint, pipeline_candidate_id, pipeline_fingerprint, requirements_revision, source_revision, evaluation_id)`.
3. **Lazy Bounded Enrichment**: `build_comparison_snapshot` caps responses (`max_alternatives <= 25`) and marks uncompiled/unestimated alternatives `NOT_GENERATED` / `NOT_ESTIMATED` rather than eagerly compiling or fetching every combination.
4. **Rejected Candidates Included Transparently**: `REJECTED_EXCLUDED` architecture-level candidates remain inspectable in comparisons while being strictly blocked from selection.
5. **Frontend Consolidation**: `<EngineeringExplorer>` consolidates comparison, selection, package export, and contextual stage details into one coherent workspace component.
