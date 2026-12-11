import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from foundation import sandbox
from foundation.app import ORIGIN, create_app
from foundation.path_safety import repository_relative_path
from foundation.v3.tech_knowledge import ResearchEvidenceRecord, TechnologyKnowledgeStore
from services.local_agent.agent import LocalAgentClient


def test_checkpoint_uses_environment_selected_database(monkeypatch, tmp_path):
    selected = tmp_path / "selected.sqlite3"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MERCURIVOPS_DATABASE", f"sqlite:///{selected.as_posix()}")
    create_app()
    with sqlite3.connect(selected) as conn:
        assert conn.execute(
            "SELECT name FROM sqlite_master WHERE name = 'agent_checkpoints'"
        ).fetchone() == ("agent_checkpoints",)
    assert not (tmp_path / "phase1.sqlite3").exists()


@pytest.mark.parametrize("path", ["/rooted.py", "..\\outside.py", "a.py:stream", "folder/NUL"])
def test_file_checks_reject_nonportable_paths(path):
    with pytest.raises(ValueError, match="portable relative path"):
        repository_relative_path(path)


def test_syntax_check_uses_isolated_python_and_minimal_environment(monkeypatch):
    monkeypatch.setenv("CUSTOM_PROVIDER_TOKEN", "fixture-secret")

    def run(command, **kwargs):
        assert command[1:4] == ["-I", "-m", "py_compile"]
        assert "CUSTOM_PROVIDER_TOKEN" not in kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(sandbox.subprocess, "run", run)
    result = sandbox.validate_in_sandbox([SimpleNamespace(path="main.py", text="pass")])
    assert result["verdict"] == "PASS" and result["executed_tests"] == 0


def test_server_grant_cannot_expand_local_access(tmp_path):
    allowed = tmp_path / "approved-project"
    unrelated = tmp_path / "unrelated-project"
    allowed.mkdir()
    unrelated.mkdir()
    (allowed / "README.md").write_text("approved", encoding="utf-8")
    (unrelated / "README.md").write_text("unrelated", encoding="utf-8")
    worker = LocalAgentClient(state_file=tmp_path / "state.json", allowed_roots=(allowed,))
    deadline = time.time() + 60
    worker._sync_grants([
        {"id": "allowed", "canonical_root": str(allowed), "expires_at": deadline,
         "allowed_ops": ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE", "EXECUTE_APPROVED_COMMANDS"]},
        {"id": "unrelated", "canonical_root": str(unrelated), "expires_at": deadline, "allowed_ops": ["READ_PROJECT"]},
    ], "workspace", "device")
    denied = worker._execute_operation(
        {"id": "reject-path", "grant_id": "unrelated", "operation_type": "snapshot", "lease_expires_at": deadline},
        "normal", "workspace",
    )
    assert denied["status"] == "BLOCKED" and "result" not in denied
    read = worker._execute_operation(
        {"id": "read-path", "grant_id": "allowed", "operation_type": "read_file", "lease_expires_at": deadline,
         "payload": {"path": "README.md"}}, "normal", "workspace",
    )
    assert read["result"]["content"] == "approved"
    write = worker._execute_operation(
        {"id": "reject-write", "grant_id": "allowed", "operation_type": "create_exec_workspace",
         "lease_expires_at": deadline}, "normal", "workspace",
    )
    assert write["status"] == "BLOCKED"


def test_knowledge_connector_preserves_private_evidence_scope(tmp_path):
    app = create_app(f"sqlite:///{tmp_path / 'knowledge.sqlite3'}")
    with TestClient(app, headers={"Origin": ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "knowledge@example.test", "password": "local-fixture-password",
        }).status_code == 201
        first = client.post("/workspaces", json={"name": "First"}).json()["id"]
        second = client.post("/workspaces", json={"name": "Second"}).json()["id"]
        store = TechnologyKnowledgeStore(session_factory=app.state.database)
        current = time.time()
        store.add_evidence(ResearchEvidenceRecord(
            evidence_id="private-fixture", technology="kubernetes", workspace_id=first,
            source_url="https://example.test/docs", source_type="official_documentation",
            retrieved_at=current, last_verified_at=current, content_hash="fixture", excerpt="Private fixture evidence.",
        ))
        catalog = client.get(f"/workspaces/{first}/connectors/catalog").json()
        assert any(item["connector_id"] == "knowledge" for item in catalog)
        first_result = client.get(f"/workspaces/{first}/knowledge/catalogue", params={"q": "kubernetes"})
        assert first_result.status_code == 200, first_result.text
        assert any(match["evidence_id"] == "private-fixture" for match in first_result.json()["matches"])
        other_result = client.get(f"/workspaces/{second}/knowledge/catalogue", params={"q": "kubernetes"})
        assert other_result.status_code == 200 and "private-fixture" not in other_result.text
        too_long = client.get(f"/workspaces/{first}/knowledge/catalogue", params={"q": "a" * 161})
        assert too_long.status_code == 422
