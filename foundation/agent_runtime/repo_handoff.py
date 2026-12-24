"""Structured repository evidence handoff contract between specialists (R4-R6).

Replaces ad-hoc prose-only delegation handoffs with a compact, deterministic
structure tracking commit identity, examined files, confirmed facts, unknowns,
and per-stage retrieval exhaustion.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RepoEvidenceHandoff:
    repository: str | None
    commit_sha: str | None
    files_examined: tuple[str, ...] = ()
    confirmed_facts: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    attempted_retrievals: int = 0
    succeeded_retrievals: int = 0
    retrieval_exhausted: bool = False
    stage_status: str = "evidence_collected"
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "repository": self.repository,
            "commit_sha": self.commit_sha,
            "files_examined": list(self.files_examined),
            "confirmed_facts": list(self.confirmed_facts),
            "unknowns": list(self.unknowns),
            "attempted_retrievals": self.attempted_retrievals,
            "succeeded_retrievals": self.succeeded_retrievals,
            "retrieval_exhausted": self.retrieval_exhausted,
            "stage_status": self.stage_status,
            "metadata": dict(self.metadata),
        }

    def render_compact_note(self) -> str:
        lines = [
            f"Repository: {self.repository or 'unresolved'} @ {self.commit_sha or 'unknown'}",
            f"Stage status: {self.stage_status} (retrievals: {self.succeeded_retrievals}/{self.attempted_retrievals}, exhausted={self.retrieval_exhausted})",
            f"Files examined ({len(self.files_examined)}): {', '.join(self.files_examined[:20]) or 'none'}",
        ]
        if self.confirmed_facts:
            lines.append("Confirmed facts: " + "; ".join(self.confirmed_facts[:10]))
        if self.unknowns:
            lines.append("Unknowns / remaining gaps: " + "; ".join(self.unknowns[:10]))
        return "\n".join(lines)


def build_repo_evidence_handoff(
    *,
    repository: str | None,
    commit_sha: str | None,
    files_examined: list[str] | tuple[str, ...] = (),
    confirmed_facts: list[str] | tuple[str, ...] = (),
    unknowns: list[str] | tuple[str, ...] = (),
    attempted_retrievals: int = 0,
    succeeded_retrievals: int = 0,
    max_retrievals: int = 4,
) -> RepoEvidenceHandoff:
    unique_files = tuple(dict.fromkeys(str(p).strip() for p in files_examined if str(p).strip()))
    exhausted = attempted_retrievals >= max_retrievals
    if unique_files and succeeded_retrievals > 0:
        status = "partial_evidence" if exhausted else "evidence_collected"
    elif exhausted:
        status = "exhausted_no_evidence"
    else:
        status = "insufficient_evidence"
    return RepoEvidenceHandoff(
        repository=repository or None,
        commit_sha=commit_sha or None,
        files_examined=unique_files,
        confirmed_facts=tuple(str(f).strip() for f in confirmed_facts if str(f).strip()),
        unknowns=tuple(str(u).strip() for u in unknowns if str(u).strip()),
        attempted_retrievals=max(0, int(attempted_retrievals)),
        succeeded_retrievals=max(0, int(succeeded_retrievals)),
        retrieval_exhausted=exhausted,
        stage_status=status,
    )
