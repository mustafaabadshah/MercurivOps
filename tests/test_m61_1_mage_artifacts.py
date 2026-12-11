"""M61.1 Phase C: Mage artifact compilation + trusted reference transformation."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.artifact_compiler import (
    ArtifactCompilationRequest,
    _validate_mage_metadata,
    compile_engineering_artifacts,
    validate_safe_artifact_path,
)
from foundation.v3.compatibility_engine import evaluate_and_rank_candidates
from foundation.v3.dataops_reference import (
    EXPECTED_ROWS,
    EXPECTED_TOTAL_SUM,
    REFERENCE_CSV,
    ReferenceDataError,
    run_pipeline,
    transform_orders,
)
from foundation.v3.incremental_indexer import IncrementalProjectIndexer
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.requirements_engine import DataOpsRequirements, build_or_refine_requirements_profile

WS = "ws_c"


def _chain(pid: str):
    docs = [SimpleNamespace(path="README.md", blob=hashlib.sha256(b"x").hexdigest()[:12], text="# Project\n")]
    snap = IncrementalProjectIndexer().index(docs, project_id=pid, workspace_id=WS, revision="rev1")
    prof = build_or_refine_requirements_profile(WS, pid, snap, message="batch ETL CSV pipeline",
                                                dataops=DataOpsRequirements(kind="dataops", execution_mode="batch"))
    arch = generate_architecture_candidates(prof, snap)
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipes)
    ev_mage = next(e for e in ev.evaluations
                   if any(c.candidate_id == e.architecture_candidate_id and c.pattern_id == "dataops_mage_pipeline"
                          for c in arch.eligible_candidates + arch.conditional_candidates))
    return prof, snap, arch, pipes, ev, ev_mage


def test_mage_artifacts_compile():
    prof, snap, arch, pipes, ev, ev_mage = _chain("proj_art")
    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipes, ev,
        request=ArtifactCompilationRequest(workspace_id=WS, project_id="proj_art", candidate_id=ev_mage.candidate_id),
    )
    mage = [a for a in bundle.artifacts if a.technology == "mage"]
    paths = {a.target_path for a in mage}
    assert "pipelines/orders/metadata.yaml" in paths
    for name in ("ingest", "validate", "transform", "load", "quality"):
        assert f"pipelines/orders/blocks/{name}.py" in paths
    assert "pipelines/orders/requirements.txt" in paths

    # Content-addressed identity is exact.
    for a in mage:
        assert a.proposed_sha256 == hashlib.sha256(a.content.encode("utf-8")).hexdigest()

    meta = next(a for a in mage if a.target_path.endswith("metadata.yaml"))
    assert any(v.validator_id == "val_mage_semantic" and v.status == "PASS" for v in meta.validations)
    ingest = next(a for a in mage if a.target_path.endswith("ingest.py"))
    assert any(v.validator_id == "val_python_ast" and v.status == "PASS" for v in ingest.validations)

    # No secrets embedded.
    joined = "\n".join(a.content for a in mage).lower()
    for token in ("api_key", "password", "secret", "token"):
        assert token not in joined


def test_mage_metadata_cycle_and_missing_upstream_rejected():
    cyclic = (
        "blocks:\n"
        "  - uuid: a\n    upstream_blocks: [b]\n"
        "  - uuid: b\n    upstream_blocks: [a]\n"
    )
    res = _validate_mage_metadata(cyclic, "hash")
    assert res[0].status == "FAIL"
    assert "block_dependency_cycle" in res[0].diagnostics

    missing = "blocks:\n  - uuid: a\n    upstream_blocks: [ghost]\n"
    res2 = _validate_mage_metadata(missing, "hash")
    assert res2[0].status == "FAIL"
    assert any("missing_upstream" in d for d in res2[0].diagnostics)


def test_unsafe_artifact_path_rejected():
    with pytest.raises(ValueError):
        validate_safe_artifact_path("../escape.py")
    with pytest.raises(ValueError):
        validate_safe_artifact_path("/etc/passwd")


def test_reference_transformation_deterministic_in_process():
    result = run_pipeline(REFERENCE_CSV)
    assert result["rows"] == list(EXPECTED_ROWS)
    assert result["total_sum"] == EXPECTED_TOTAL_SUM
    assert result["quality_pass"] is True


def test_reference_transformation_executes_in_separate_process():
    script = (
        "import json\n"
        "from foundation.v3.dataops_reference import REFERENCE_CSV, run_pipeline\n"
        "print(json.dumps(run_pipeline(REFERENCE_CSV)))\n"
    )
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                         cwd=str(Path(__file__).resolve().parents[1]))
    assert out.returncode == 0, out.stderr
    payload = json.loads(out.stdout)
    assert payload["total_sum"] == EXPECTED_TOTAL_SUM
    assert payload["rows"] == list(EXPECTED_ROWS)


def test_reference_negative_cases():
    with pytest.raises(ReferenceDataError):
        transform_orders("record_id,category\nr1,alpha\n")  # missing columns
    with pytest.raises(ReferenceDataError):
        transform_orders("record_id,category,quantity,unit_price\nr1,alpha,x,1.00\n")  # invalid quantity
    with pytest.raises(ReferenceDataError):
        transform_orders("record_id,category,quantity,unit_price\nbad id!,alpha,1,1.00\n")  # invalid id
    with pytest.raises(ReferenceDataError):
        transform_orders("record_id,category,quantity,unit_price\nr1,a,1,1.00\nr1,b,2,2.00\n")  # duplicate


def _chain_mlops(pid: str):
    docs = [SimpleNamespace(path="README.md", blob=hashlib.sha256(b"x").hexdigest()[:12], text="# Project\n")]
    snap = IncrementalProjectIndexer().index(docs, project_id=pid, workspace_id=WS, revision="rev1")
    prof = build_or_refine_requirements_profile(WS, pid, snap, message="mlops batch pipeline",
                                                dataops=DataOpsRequirements(kind="mlops", model_artifact_persistence=True, batch_inference=True))
    arch = generate_architecture_candidates(prof, snap)
    pipes = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipes)
    ev_mage = next(e for e in ev.evaluations
                   if any(c.candidate_id == e.architecture_candidate_id and c.pattern_id == "dataops_mage_pipeline"
                          for c in arch.eligible_candidates + arch.conditional_candidates))
    return prof, snap, arch, pipes, ev, ev_mage


def test_distinct_mlops_artifacts_compile():
    prof, snap, arch, pipes, ev, ev_mage = _chain_mlops("proj_mlops")
    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipes, ev,
        request=ArtifactCompilationRequest(workspace_id=WS, project_id="proj_mlops", candidate_id=ev_mage.candidate_id),
    )
    mage = [a for a in bundle.artifacts if a.technology == "mage"]
    paths = {a.target_path for a in mage}
    assert "pipelines/model_ops/metadata.yaml" in paths
    for name in ("prepare", "train", "evaluate", "persist_model", "batch_inference"):
        assert f"pipelines/model_ops/blocks/{name}.py" in paths
    # Must NOT silently generate the DataOps orders pipeline for an MLOps request.
    assert "pipelines/orders/metadata.yaml" not in paths
    for a in mage:
        assert a.proposed_sha256 == hashlib.sha256(a.content.encode("utf-8")).hexdigest()
    meta = next(a for a in mage if a.target_path.endswith("model_ops/metadata.yaml"))
    assert any(v.validator_id == "val_mage_semantic" and v.status == "PASS" for v in meta.validations)
    assert "api_key" not in "\n".join(a.content for a in mage).lower()

def test_dataops_transform_block_mirrors_reference_logic():
    prof, snap, arch, pipes, ev, ev_mage = _chain("proj_refeq")
    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipes, ev,
        request=ArtifactCompilationRequest(workspace_id=WS, project_id="proj_refeq", candidate_id=ev_mage.candidate_id),
    )
    transform = next(a for a in bundle.artifacts if a.target_path.endswith("blocks/transform.py"))
    # Mirrors reference logic: Decimal arithmetic + deterministic record_id ordering.
    assert "Decimal" in transform.content
    assert "sort_values(\"record_id\")" in transform.content

def test_mage_block_import_path_matches_pinned_oss_0_9_81():
    # Mage OSS 0.9.81 (commit 06ace39fc2db6726a02bb09b342042f30e05a559) defines block
    # decorators in mage_ai.data_preparation.decorators, not mage_ai.decorators.
    bundles = []
    prof, snap, arch, pipes, ev, ev_mage = _chain("proj_imp_do")
    bundles.append(compile_engineering_artifacts(prof, snap, arch, pipes, ev, request=ArtifactCompilationRequest(
        workspace_id=WS, project_id="proj_imp_do", candidate_id=ev_mage.candidate_id)))
    prof, snap, arch, pipes, ev, ev_mage = _chain_mlops("proj_imp_ml")
    bundles.append(compile_engineering_artifacts(prof, snap, arch, pipes, ev, request=ArtifactCompilationRequest(
        workspace_id=WS, project_id="proj_imp_ml", candidate_id=ev_mage.candidate_id)))
    for bundle in bundles:
        for a in bundle.artifacts:
            if a.artifact_format == "python":
                assert "from mage_ai.data_preparation.decorators import" in a.content, a.target_path
                assert "from mage_ai.decorators import" not in a.content, a.target_path
