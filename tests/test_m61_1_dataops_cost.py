"""M61.1 Phase B3: Mage cost dispatch + real M47 bill-of-resources consumption."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.cost_engine import estimate_pipeline_cost
from foundation.v3.incremental_indexer import IncrementalProjectIndexer
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.pricing_intelligence import UsageScenario, build_bill_of_resources
from foundation.v3.requirements_engine import DataOpsRequirements, build_or_refine_requirements_profile


def _snap(project_id: str):
    docs = [SimpleNamespace(path="README.md", blob=hashlib.sha256(b"x").hexdigest()[:12], text="# Project\n")]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id="ws_cost", revision="rev1")


def test_pipeline_cost_dispatch_routes_mage():
    est = estimate_pipeline_cost("mage", "mage_runtime")
    assert est.completeness == "partial"
    assert any(b["label"] == "mage_oss_core_license" and b["status"] == "verified" for b in est.breakdown)
    # Non-Mage runtimes still use the generic illustrative profile.
    assert estimate_pipeline_cost("github_actions", "vps").completeness in {"complete", "partial"}


def test_m47_bill_of_resources_includes_mage_runtime_unknown():
    snap = _snap("proj_cost")
    prof = build_or_refine_requirements_profile(
        "ws_cost", "proj_cost", snap, message="batch ETL data pipeline over CSV",
        dataops=DataOpsRequirements(kind="dataops", execution_mode="batch"),
    )
    arch = generate_architecture_candidates(prof, snap)
    arch_cand = next(c for c in arch.eligible_candidates + arch.conditional_candidates
                     if c.pattern_id == "dataops_mage_pipeline")
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    pipe = next(p for p in pipes.eligible_candidates + pipes.conditional_candidates
                if p.deployment_strategy == "mage_governed_run")

    bor = build_bill_of_resources(prof, arch_cand, pipe, scenario=UsageScenario())
    mage_items = [i for i in bor.items if i.resource_id == "res_mage_runtime"]
    assert mage_items, [i.resource_id for i in bor.items]
    assert mage_items[0].technology == "mage"
    assert mage_items[0].unknown_fields  # runtime cost stays unknown, not fabricated
