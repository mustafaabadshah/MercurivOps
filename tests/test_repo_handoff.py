from __future__ import annotations

from foundation.agent_runtime.repo_handoff import build_repo_evidence_handoff


def test_repo_evidence_handoff_tracks_coverage_and_exhaustion() -> None:
    h = build_repo_evidence_handoff(
        repository="mustafaabadshah/Ouroboros",
        commit_sha="9fced95c",
        files_examined=["README.md", ".github/workflows/ci.yml", "README.md"],
        confirmed_facts=["FastAPI backend", "React + Vite frontend"],
        unknowns=["No Helm chart found"],
        attempted_retrievals=4,
        succeeded_retrievals=3,
        max_retrievals=4,
    )
    assert h.files_examined == ("README.md", ".github/workflows/ci.yml")
    assert h.retrieval_exhausted is True
    assert h.stage_status == "partial_evidence"
    note = h.render_compact_note()
    assert "9fced95c" in note
    assert "No Helm chart found" in note


def test_repo_evidence_handoff_exhausted_without_evidence() -> None:
    h = build_repo_evidence_handoff(
        repository="org/private-app",
        commit_sha=None,
        attempted_retrievals=4,
        succeeded_retrievals=0,
        max_retrievals=4,
    )
    assert h.stage_status == "exhausted_no_evidence"
    assert h.files_examined == ()
    assert h.as_dict()["retrieval_exhausted"] is True
