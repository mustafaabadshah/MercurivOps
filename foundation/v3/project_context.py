from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

SourceType = Literal[
    "git_repository",
    "local_directory",
    "ide_workspace",
    "uploaded_archive",
    "ssh_host",
    "cloud_account",
    "kubernetes_cluster",
    "ci_server",
    "mcp_connection",
    "documentation_source",
    "empty_project",
]


class EvidenceReference(BaseModel):
    source_id: str
    path: str
    revision: str | None = None
    line_range: str | None = None
    content_hash: str | None = None
    analysis_method: str = "indexed_snapshot"


class RepositoryRevision(BaseModel):
    provider: str
    full_name: str
    commit_sha: str
    branch: str = "main"
    visibility: Literal["public", "private", "unknown"] = "unknown"


class ConnectedDevice(BaseModel):
    device_id: str
    workspace_id: str
    hostname: str
    os_family: str = "windows"
    status: Literal["enrolled", "revoked"] = "enrolled"


class DirectoryGrant(BaseModel):
    grant_id: str
    workspace_id: str
    device_id: str
    canonical_root: str
    expires_at: float
    revoked: bool = False
    read_only: bool = True


class ProjectSource(BaseModel):
    source_id: str
    source_type: SourceType
    label: str
    provider: str | None = None
    connection_ref: str | None = None
    maturity: str = "T3"
    revision: RepositoryRevision | None = None
    directory_grant: DirectoryGrant | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProjectConstraints(BaseModel):
    team_size: str = "small"
    budget_sensitivity: str = "cost_conscious"
    prefer_managed: bool = True
    require_kubernetes: bool = False
    allow_kubernetes: bool = True
    allow_self_hosted: bool = True
    compliance_profile: str = "standard"


class ProjectContext(BaseModel):
    project_id: str
    workspace_id: str
    name: str
    sources: list[ProjectSource] = Field(default_factory=list)
    targets: list[str] = Field(default_factory=list)
    constraints: ProjectConstraints = Field(default_factory=ProjectConstraints)
    technology_inventory: list[str] = Field(default_factory=list)
    engineering_policies: list[str] = Field(default_factory=lambda: ["preserve_existing_valid_configs", "no_direct_main_mutation"])
    evidence: list[EvidenceReference] = Field(default_factory=list)


def project_context_from_repository(workspace_id: str, repo: Any, docs: list[Any] | None = None) -> ProjectContext:
    """Map an existing M00-M32 Repository record into a canonical v3.0 ProjectContext."""
    source = ProjectSource(
        source_id=str(getattr(repo, "id", "repo-1")),
        source_type="git_repository",
        label=str(getattr(repo, "name", "repository")),
        provider="github",
        connection_ref=f"github_installation:{getattr(repo, 'installation_id', 0)}",
        maturity="T5",
        revision=RepositoryRevision(
            provider="github",
            full_name=str(getattr(repo, "name", "repository")),
            commit_sha=str(getattr(repo, "commit", "") or "HEAD"),
        ),
    )
    ev = [
        EvidenceReference(
            source_id=source.source_id,
            path=str(getattr(d, "path", "")),
            revision=source.revision.commit_sha if source.revision else None,
            content_hash=str(getattr(d, "blob", "")) or None,
        )
        for d in (docs or [])[:25]
    ]
    return ProjectContext(
        project_id=f"proj_{source.source_id}",
        workspace_id=workspace_id,
        name=source.label,
        sources=[source],
        evidence=ev,
    )
