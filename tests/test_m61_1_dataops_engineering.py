"""M61.1 Phase B: DataOps/MLOps engineering integration through existing M42-M44 engines."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.incremental_indexer import IncrementalProjectIndexer, ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import (
    DATAOPS_ROLE_SEQUENCE,
    MLOPS_ROLE_SEQUENCE,
    build_default_stage_registry,
    enumerate_pipeline_candidates,
)
from foundation.v3.requirements_engine import build_or_refine_requirements_profile

FILES = {"README.md": "# Project\n\nOperations workspace.\n"}


def _snap(project_id: str, workspace: str = "ws_do") -> ProjectIntelligenceSnapshot:
    docs = [
        SimpleNamespace(path=p, blob=hashlib.sha256(c.encode()).hexdigest()[:12], text=c)
        for p, c in FILES.items()
    ]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace, revision="rev1")


def _arch(project_id: str, message: str, dataops=None):
    snap = _snap(project_id)
    prof = build_or_refine_requirements_profile("ws_do", project_id, snap, message=message, dataops=dataops)
    return prof, snap, generate_architecture_candidates(prof, snap)


def _mage_arch(arch):
    return next((c for c in arch.eligible_candidates + arch.conditional_candidates
                 if c.pattern_id == "dataops_mage_pipeline"), None)


def test_suitable_dataops_requirements_generate_mage_pipeline():
    prof, snap, arch = _arch("proj_do", "Build a batch ETL data pipeline that ingests CSV, validates schema, transforms and loads data.")
    cand = _mage_arch(arch)
    assert cand is not None, [c.pattern_id for c in arch.eligible_candidates + arch.conditional_candidates]
    assert cand.deployment_topology == "data_pipeline"
    assert cand.eligibility in {"ELIGIBLE", "CONDITIONAL"}
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    pipe = next((p for p in pipes.eligible_candidates + pipes.conditional_candidates
                 if p.deployment_strategy == "mage_governed_run"), None)
    assert pipe is not None
    assert tuple(s.logical_role for s in pipe.stages) == DATAOPS_ROLE_SEQUENCE
    assert pipe.eligible_for_m45 is True
    assert any("cost" in u.lower() for u in pipe.unknowns)


def test_streaming_requirements_exclude_mage():
    arch = _arch("proj_stream", "Build a streaming data pipeline with Kafka for real-time ingestion.")[2]
    assert _mage_arch(arch) is None


def test_non_dataops_project_has_no_mage_candidate():
    arch = _arch("proj_vps", "Deploy the application on an existing VPS; avoid Docker and Kubernetes.")[2]
    assert _mage_arch(arch) is None
    # Historical alternatives remain available.
    assert any(c.pattern_id == "single_vps_native" for c in arch.eligible_candidates + arch.conditional_candidates)


def test_mlops_requirements_generate_mlops_dag():
    prof, snap, arch = _arch(
        "proj_ml", "Create an MLOps batch pipeline that prepares training data, trains a model, evaluates it and runs batch inference.",
    )
    cand = _mage_arch(arch)
    assert cand is not None
    assert cand.deployment_topology == "mlops_pipeline"
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    pipe = next(p for p in pipes.eligible_candidates + pipes.conditional_candidates
                if p.deployment_strategy == "mage_governed_run")
    assert tuple(s.logical_role for s in pipe.stages) == MLOPS_ROLE_SEQUENCE


def test_dataops_stage_strategies_registered():
    reg = build_default_stage_registry()
    assert reg.list_by_role("data_ingestion")[0].technology == "mage"
    assert reg.list_by_role("model_training")[0].technology == "mage"
    # Historical CI/CD catalogue intact.
    assert reg.list_by_role("ci_engine")


def test_mage_cost_profile_keeps_runtime_costs_unknown():
    from foundation.v3.cost_engine import estimate_for_mage_pipeline

    est = estimate_for_mage_pipeline()
    assert est.completeness == "partial"
    assert est.monthly_total == "0.00"  # only the $0 OSS license is known
    statuses = {b["label"]: b["status"] for b in est.breakdown}
    assert statuses["mage_oss_core_license"] == "verified"
    for label in ("mage_runtime_compute", "mage_artifact_storage", "mage_pipeline_operations", "mage_egress_bandwidth"):
        assert statuses[label] == "unknown"
    assert est.unknown_costs


def test_structured_batch_overrides_ambiguous_streaming_text():
    from foundation.v3.requirements_engine import DataOpsRequirements

    # Heuristic text says streaming, but structured requirements are authoritative: batch.
    prof, _, arch = _arch(
        "proj_struct_batch",
        "Build a real-time streaming data pipeline with Kafka.",
        dataops=DataOpsRequirements(kind="dataops", execution_mode="batch", processing="etl"),
    )
    assert prof.dataops is not None and prof.dataops.execution_mode == "batch"
    assert _mage_arch(arch) is not None


def test_structured_streaming_excludes_mage():
    from foundation.v3.requirements_engine import DataOpsRequirements

    arch = _arch(
        "proj_struct_stream",
        "Batch ETL pipeline over CSV files.",
        dataops=DataOpsRequirements(kind="dataops", execution_mode="streaming"),
    )[2]
    assert _mage_arch(arch) is None


def test_structured_mlops_requires_kind():
    from foundation.v3.requirements_engine import DataOpsRequirements

    prof, snap, arch = _arch(
        "proj_struct_ml",
        "Unrelated objective text.",
        dataops=DataOpsRequirements(kind="mlops", model_artifact_persistence=True, batch_inference=True),
    )
    cand = _mage_arch(arch)
    assert cand is not None and cand.deployment_topology == "mlops_pipeline"
    pipe = next(p for p in enumerate_pipeline_candidates(arch, prof, snap).eligible_candidates
                + enumerate_pipeline_candidates(arch, prof, snap).conditional_candidates
                if p.deployment_strategy == "mage_governed_run")
    assert tuple(s.logical_role for s in pipe.stages) == MLOPS_ROLE_SEQUENCE


def test_structured_unknown_mode_stays_unknown():
    from foundation.v3.requirements_engine import DataOpsRequirements

    prof, _, arch = _arch(
        "proj_struct_unknown",
        "Data pipeline of unspecified cadence.",
        dataops=DataOpsRequirements(kind="dataops", execution_mode="unknown"),
    )
    assert prof.dataops.execution_mode == "unknown"
    assert _mage_arch(arch) is not None  # unknown mode is not treated as streaming
