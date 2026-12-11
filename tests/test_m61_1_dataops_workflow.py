"""M61.1 Phase B3: full DataOps engineering workflow, persistence and invalidation."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.compatibility_engine import (
    evaluate_and_rank_candidates,
    export_m46_handoff,
    invalidate_compatibility_evaluation,
)
from foundation.v3.incremental_indexer import IncrementalProjectIndexer
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.pricing_intelligence import UsageScenario, build_bill_of_resources
from foundation.v3.requirements_engine import (
    DataOpsRequirements,
    EngineeringRequirementsProfile,
    build_or_refine_requirements_profile,
    export_m43_handoff,
)


def _snap(project_id: str, workspace: str = "ws_wf"):
    docs = [SimpleNamespace(path="README.md", blob=hashlib.sha256(b"x").hexdigest()[:12], text="# Project\n")]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace, revision="rev1")


def _profile(pid: str, dataops, ws: str = "ws_wf"):
    snap = _snap(pid, ws)
    prof = build_or_refine_requirements_profile(ws, pid, snap, message="data pipeline", dataops=dataops)
    return prof, snap


def test_dataops_requirements_persist_and_handoff():
    prof, _ = _profile("proj_persist", DataOpsRequirements(kind="dataops", execution_mode="batch", data_residency="EU"))
    reloaded = EngineeringRequirementsProfile.model_validate_json(prof.model_dump_json())
    assert reloaded.dataops is not None
    assert reloaded.dataops.execution_mode == "batch"
    assert reloaded.dataops.data_residency == "EU"
    handoff = export_m43_handoff(reloaded)
    assert handoff.dataops is not None and handoff.dataops.execution_mode == "batch"


def test_complete_engineering_workflow_for_mage():
    prof, snap = _profile("proj_flow", DataOpsRequirements(kind="dataops", execution_mode="batch", processing="etl"))
    arch = generate_architecture_candidates(prof, snap)
    mage_arch = next(c for c in arch.eligible_candidates + arch.conditional_candidates
                     if c.pattern_id == "dataops_mage_pipeline")
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    mage_pipe = next(p for p in pipes.eligible_candidates + pipes.conditional_candidates
                     if p.deployment_strategy == "mage_governed_run")

    ev = evaluate_and_rank_candidates(prof, snap, arch, pipes)
    ev_mage = next(e for e in ev.evaluations if e.architecture_candidate_id == mage_arch.candidate_id)
    # No connected Mage runtime -> conditional opportunity, never execution-ready.
    assert ev_mage.ranking_group == "CONDITIONAL_OPPORTUNITIES"
    assert ev_mage.operational_availability in {"REQUIRES_CONNECTION", "REQUIRES_INSTALLATION", "UNVERIFIED"}

    # Compatibility -> M46 artifact handoff carries the pipeline identity.
    handoff = export_m46_handoff(ev, ev_mage.candidate_id, arch, pipes)
    assert handoff.pipeline_fingerprint == mage_pipe.fingerprint

    # Real M47 bill-of-resources carries Mage runtime as unknown cost.
    bor = build_bill_of_resources(prof, mage_arch, mage_pipe, scenario=UsageScenario())
    assert any(i.resource_id == "res_mage_runtime" for i in bor.items)


def test_material_requirement_change_invalidates_downstream():
    prof1, snap = _profile("proj_inval", DataOpsRequirements(kind="dataops", execution_mode="batch"))
    arch = generate_architecture_candidates(prof1, snap)
    pipes = enumerate_pipeline_candidates(arch, prof1, snap)
    ev = evaluate_and_rank_candidates(prof1, snap, arch, pipes)

    prof2 = build_or_refine_requirements_profile(
        "ws_wf", "proj_inval", snap, message="data pipeline changed to streaming",
        dataops=DataOpsRequirements(kind="dataops", execution_mode="streaming"), prior_profile=prof1,
    )
    assert prof2.revision == prof1.revision + 1
    assert prof2.revision_digest != prof1.revision_digest

    stale = invalidate_compatibility_evaluation(ev, current_requirements_revision=prof2.revision)
    assert stale.stale is True and stale.status == "STALE"


def test_unknown_mode_is_not_confirmed_batch():
    prof, snap = _profile("proj_unknown_mode", DataOpsRequirements(kind="dataops", execution_mode="unknown"))
    arch = generate_architecture_candidates(prof, snap)
    cand = next(c for c in arch.eligible_candidates + arch.conditional_candidates
                if c.pattern_id == "dataops_mage_pipeline")
    # Unknown execution mode stays conditional (unknown cost + unconnected runtime), never ELIGIBLE.
    assert cand.eligibility == "CONDITIONAL"
