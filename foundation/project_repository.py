"""Which connected repository a project's GitHub operations may act on."""
from __future__ import annotations

from sqlalchemy import select

from foundation.store import Project, ProjectSourceRecord, Repository


def select_project_repository(db, workspace_id: str, project_id: str) -> Repository | None:
    """Return the project's own repository, or None rather than guess between repositories.

    A write aimed at the wrong repository is worse than a refusal.
    """
    repositories = db.scalars(
        select(Repository).where(Repository.workspace_id == workspace_id, ~Repository.revoked)
    ).all()
    project = db.get(Project, project_id)
    if project is None or project.workspace_id != workspace_id:
        return None
    source = db.get(ProjectSourceRecord, project.active_source_id) if project.active_source_id else None
    if source is not None and source.project_id == project_id:
        for repository in repositories:
            if repository.name.casefold() == source.label.casefold() or str(repository.github_id) == source.resource_id:
                return repository
        # The project names a repository ("owner/name") that is not connected.
        if "/" in source.label:
            return None
    return repositories[0] if len(repositories) == 1 else None
