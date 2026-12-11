"""M61.1 Phase C residual: real application/database M49 workflow, recreation and invalidation."""

from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as app_module
from foundation.store import (
    CompatibilityEvaluationRecord,
    PipelineGenerationRecord,
    Project,
    ProjectSourceRecord,
    RequirementsProfileRecord,
)
from foundation.v3.compatibility_engine import CompatibilityEvaluationResult
from foundation.v3.incremental_indexer import IncrementalProjectIndexer
from foundation.v3.pipeline_engine import PipelineGenerationResult
from foundation.v3.requirements_engine import (
    DataOpsRequirements,
    build_or_refine_requirements_profile,
)

EMAIL = "dataops-app@example.test"
PW = "fixture-dataops-app-password"


def _snap(ws: str, pid: str):
    docs = [SimpleNamespace(path="README.md", blob="blob1", text="# p\n")]
    return IncrementalProjectIndexer().index(docs, project_id=pid, workspace_id=ws, revision="rev1")


def _seed(app, client, pid: str, dataops) -> tuple[str, object]:
    client.post("/auth/register", json={"email": EMAIL, "password": PW})
    ws = client.post("/workspaces", json={"name": "DataOps App"}).json()["id"]
    snap = _snap(ws, pid)
    prof = build_or_refine_requirements_profile(ws, pid, snap, message="batch ETL CSV pipeline", dataops=dataops)
    _save_profile(app, prof)
    with app.state.database.begin() as db:
        db.add(Project(id=pid, workspace_id=ws, name="DataOps", created_at=1, updated_at=1, active_source_id="src1"))
        db.add(ProjectSourceRecord(id="src1", project_id=pid, workspace_id=ws, source_type="upload", label="seed",
                                   commit_sha="rev1", created_at=1, updated_at=1,
                                   snapshot_json=json.dumps([{"path": "README.md", "blob": "blob1", "text": "# p\n"}])))
    return ws, prof


def _save_profile(app, prof):
    with app.state.database.begin() as db:
        db.add(RequirementsProfileRecord(
            id=f"{prof.profile_id}_r{prof.revision}", workspace_id=prof.workspace_id, project_id=prof.project_id,
            revision=prof.revision, readiness_status=prof.readiness.status, revision_digest=prof.revision_digest,
            source_snapshot_id=prof.source_snapshot_id, source_revision=prof.source_revision,
            profile_json=prof.model_dump_json(), created_at=1, updated_at=1,
        ))


def _mage_candidate(app, ws: str, pid: str) -> str:
    with app.state.database.begin() as db:
        pr = db.scalar(select(PipelineGenerationRecord).where(
            PipelineGenerationRecord.workspace_id == ws, PipelineGenerationRecord.project_id == pid
        ).order_by(PipelineGenerationRecord.created_at.desc()))
        pipes = PipelineGenerationResult.model_validate_json(pr.result_json)
        mage_pipe = next(p for p in pipes.eligible_candidates + pipes.conditional_candidates
                         if p.deployment_strategy == "mage_governed_run")
        er = db.scalar(select(CompatibilityEvaluationRecord).where(
            CompatibilityEvaluationRecord.workspace_id == ws, CompatibilityEvaluationRecord.project_id == pid
        ).order_by(CompatibilityEvaluationRecord.created_at.desc()))
        ev = CompatibilityEvaluationResult.model_validate_json(er.result_json)
        return next(e.candidate_id for e in ev.evaluations if e.pipeline_candidate_id == mage_pipe.candidate_id)


def test_persisted_m49_workflow_compiles_mage_and_survives_recreation(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'app.sqlite3'}"
    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c:
        ws, _ = _seed(app, c, "proj_app", DataOpsRequirements(kind="dataops", execution_mode="batch"))
        assert c.post(f"/workspaces/{ws}/projects/proj_app/workflow/recommend", json={}).status_code == 200
        assert c.get(f"/workspaces/{ws}/projects/proj_app/architectures").json()["generations"]
        assert c.get(f"/workspaces/{ws}/projects/proj_app/costs").status_code == 200
        cand = _mage_candidate(app, ws, "proj_app")
        compiled = c.post(f"/workspaces/{ws}/projects/proj_app/artifacts/compile", json={"candidate_id": cand})
        assert compiled.status_code == 200, compiled.text
        bundle = compiled.json()
        assert bundle["bundle_id"]
        assert any(a["target_path"].endswith("metadata.yaml") for a in bundle["artifacts"])
        assert len([a for a in bundle["artifacts"] if a["technology"] == "mage"]) >= 7
        bundle_id = bundle["bundle_id"]

    # Application recreation on the same database.
    app2 = app_module.create_app(db_url)
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c2.post("/auth/login", json={"email": EMAIL, "password": PW}).status_code == 200
        req = c2.get(f"/workspaces/{ws}/projects/proj_app/requirements").json()
        assert req["dataops"]["execution_mode"] == "batch"
        arts = c2.get(f"/workspaces/{ws}/projects/proj_app/artifacts").json()
        assert arts["latest"]["bundle_id"] == bundle_id
        assert any(a["technology"] == "mage" for a in arts["latest"]["artifacts"])


def test_requirement_change_invalidates_app_artifacts(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'inval.sqlite3'}"
    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c:
        ws, prof1 = _seed(app, c, "proj_inval", DataOpsRequirements(kind="dataops", execution_mode="batch"))
        assert c.post(f"/workspaces/{ws}/projects/proj_inval/workflow/recommend", json={}).status_code == 200
        cand = _mage_candidate(app, ws, "proj_inval")
        assert c.post(f"/workspaces/{ws}/projects/proj_inval/artifacts/compile", json={"candidate_id": cand}).status_code == 200
        first = c.get(f"/workspaces/{ws}/projects/proj_inval/artifacts").json()["latest"]
        assert first["stale"] is False

        # Material change: batch -> streaming (unsupported by the current Mage integration).
        prof2 = build_or_refine_requirements_profile(
            ws, "proj_inval", _snap(ws, "proj_inval"), message="switch to streaming",
            dataops=DataOpsRequirements(kind="dataops", execution_mode="streaming"), prior_profile=prof1,
        )
        _save_profile(app, prof2)
        after = c.get(f"/workspaces/{ws}/projects/proj_inval/artifacts").json()["latest"]
        assert after["stale"] is True
        assert after["bundle_id"] == first["bundle_id"]  # historical record retained, not deleted
