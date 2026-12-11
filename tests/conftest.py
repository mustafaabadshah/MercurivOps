import socket
from types import SimpleNamespace

import pytest

from foundation import app as app_module


@pytest.fixture
def local_reference_port():
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


@pytest.fixture
def runtime_manifest_repository(monkeypatch):
    """Supply the synthetic GitHub repository used by the milestone API tests."""
    from foundation.v3.project_context import ProjectContext, ProjectSource, RepositoryRevision

    original = app_module.onboard_repository_from_url

    def onboard(url, *, workspace_id):
        if url != "https://github.com/fixture/runtime-manifest":
            return original(url, workspace_id=workspace_id)

        full_name = "fixture/runtime-manifest"
        commit = "b" * 40
        project = ProjectContext(
            project_id="fixture_runtime_manifest",
            workspace_id=workspace_id,
            name=full_name,
            sources=[
                ProjectSource(
                    source_id="runtime-manifest",
                    source_type="git_repository",
                    label=full_name,
                    provider="github",
                    maturity="T3",
                    revision=RepositoryRevision(
                        provider="github", full_name=full_name, commit_sha=commit, visibility="public"
                    ),
                )
            ],
        )
        docs = [
            SimpleNamespace(
                path="pyproject.toml",
                blob="fixture-pyproject",
                text='[project]\nname = "runtime-manifest"\nrequires-python = ">=3.11"\ndependencies = ["fastapi"]\n',
            ),
            SimpleNamespace(path="app.py", blob="fixture-app", text="from fastapi import FastAPI\napp = FastAPI()\n"),
        ]
        return project, docs, {"status": "onboarded", "provider": "github", "commit_sha": commit}

    monkeypatch.setattr(app_module, "onboard_repository_from_url", onboard)
