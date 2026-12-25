from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from foundation.project_repository import select_project_repository
from foundation.store import Base, Project, ProjectSourceRecord, Repository


def _db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    return Session(engine)


def _repo(number: int, name: str) -> Repository:
    return Repository(id=f"r{number}", workspace_id="w", connected_by="u", github_id=number,
                      installation_id=1, name=name)


def _project(db, label: str | None) -> None:
    db.add(Project(id="p", workspace_id="w", name="P", active_source_id="s" if label else None,
                   created_at=1, updated_at=1))
    if label:
        db.add(ProjectSourceRecord(id="s", project_id="p", workspace_id="w", source_type="repository",
                                   label=label, created_at=1, updated_at=1))
    db.flush()


def test_the_project_gets_its_own_repository_not_the_first_one():
    with _db() as db:
        db.add_all([_repo(1, "me/first"), _repo(2, "me/second")])
        _project(db, "me/second")
        assert select_project_repository(db, "w", "p").name == "me/second"


def test_an_unclear_or_unconnected_repository_is_refused():
    with _db() as db:
        db.add_all([_repo(1, "me/first"), _repo(2, "me/second")])
        _project(db, None)
        assert select_project_repository(db, "w", "p") is None
    with _db() as db:
        db.add(_repo(1, "me/first"))
        _project(db, "me/other")
        assert select_project_repository(db, "w", "p") is None


def test_a_single_repository_still_works_without_a_named_source():
    with _db() as db:
        db.add(_repo(1, "me/first"))
        _project(db, None)
        assert select_project_repository(db, "w", "p").name == "me/first"
