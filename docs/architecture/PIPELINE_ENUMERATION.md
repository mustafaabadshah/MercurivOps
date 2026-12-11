# Universal Pipeline DAG Enumeration (M44)

## Lazy Constraint-Aware Search

1. **Architecture Filtering:** Excludes `REJECTED` and `STALE` M43 architectures immediately.
2. **Lazy Generator (`_lazy_enumerate_for_arch`):** Yields strategy combinations incrementally without materializing the full Cartesian product in memory.
3. **Early Branch Pruning:** Prunes prohibited technologies (via `TechnologyKnowledgeStore` scoped dependency expansion), required CI engines, incompatible topologies, and artifact mismatches before expanding downstream stages.
4. **Fair Multi-Architecture Round-Robin:** Distributes `SearchBudget` across eligible/conditional architectures using `per_architecture_quota` so the first architecture never starves the rest.
5. **DAG & Governance Validation (`validate_pipeline_dag`):** Uses Kahn's topological sort (`collections.deque`) to reject cycles in normal execution edges, compute `parallel_stage_groups`, verify artifact producer-before-consumer ordering, and enforce mandatory approval and test gates before mutating deployments.
6. **Semantic Fingerprinting (`compute_pipeline_fingerprint`):** Deduplicates equivalent DAGs differing only in incidental IDs or stage ordering while preserving distinct topologies, CI engines, runners, artifacts, and recovery semantics.
7. **Stale Invalidation (`invalidate_pipeline_generation`):** Marks stored generations `STALE` when `requirements_revision`, `source_revision`, `catalogue_version`, or upstream architecture staleness changes.
