"""M40-A production workflow runtime composition tests (normal create_app startup)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from foundation.store import (
    Base,
    EnrolledDevice,
    LocalDirectoryGrant,
    ProjectSourceRecord,
    Workspace,
    WorkspaceProviderKey,
)
from foundation.v3.validation_contract import FailClosedIsolationBackend
from foundation.v3.workflow_composition import (
    WorkflowRuntimeConfig,
    _configured_roots_resolver,
    _local_directory_grants_resolver,
    build_workspace_credential_resolver,
    compose_workflow_runtime,
)
from foundation.v3.workflow_proposer import WorkflowConfigurationError


@pytest.fixture()
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("MERCURIVOPS_WORKFLOW_") or key.startswith("MERCURIVOPS_WORKFLOW_LIVE_"):
            monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_runtime_config_defaults_are_safe(clean_env):
    cfg = WorkflowRuntimeConfig.from_env({})
    assert cfg.evidence_mode == "m50"
    assert cfg.lease_seconds == 300
    assert cfg.proposer.mode == "disabled"
    assert cfg.proposer.operator_live_enabled is False
    assert cfg.proposer.live_max_cost_usd == 0.0
    assert cfg.source_resolver_mode == "disabled"
    assert cfg.source_roots is None
    assert cfg.validation_isolation_mode == "fail_closed"
    assert Path(cfg.workspace_base_dir).is_absolute()


def test_invalid_environment_configuration_fails_closed(tmp_path: Path):
    bad_envs = [
        {"MERCURIVOPS_WORKFLOW_EVIDENCE_MODE": "live_magic"},
        {"MERCURIVOPS_WORKFLOW_LEASE_SECONDS": "0"},
        {"MERCURIVOPS_WORKFLOW_LEASE_SECONDS": "3601"},
        {"MERCURIVOPS_WORKFLOW_LEASE_SECONDS": "abc"},
        {"MERCURIVOPS_WORKFLOW_PROPOSER_MODE": "wild"},
        {"MERCURIVOPS_WORKFLOW_LIVE_PROVIDER": "not-a-provider"},
        {"MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD": "-1"},
        {"MERCURIVOPS_WORKFLOW_LIVE_MAX_COST_USD": "nan"},
        {"MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "client_supplied"},
        {"MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots"},
        {"MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots", "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": "not-json"},
        {"MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots", "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": "{}"},
        {
            "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
            "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps({"github_repository_id:1": "relative/path"}),
        },
        {
            "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
            "MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION": "unsafe_local_shell",
            "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps({"github_repository_id:1": str(tmp_path)}),
        },
        {"MERCURIVOPS_WORKFLOW_VALIDATION_ISOLATION": "os_sandbox_not_available"},
        {
            "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
            "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps({"github_repository_id:1": str(tmp_path / "missing")}),
        },
    ]
    for env in bad_envs:
        with pytest.raises(WorkflowConfigurationError):
            WorkflowRuntimeConfig.from_env(env)


def test_configured_roots_rejects_symlink_source_root(tmp_path: Path):
    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted")
    env = {
        "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
        "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps({"github_repository_id:1": str(link)}),
    }
    with pytest.raises(WorkflowConfigurationError):
        WorkflowRuntimeConfig.from_env(env)


def test_compose_workflow_runtime_sets_all_production_dependencies(tmp_path: Path, clean_env):
    root = tmp_path / "repo"
    root.mkdir()
    base = tmp_path / "wf_base"
    env = {
        "MERCURIVOPS_WORKFLOW_EVIDENCE_MODE": "managed_investigation",
        "MERCURIVOPS_WORKFLOW_LEASE_SECONDS": "120",
        "MERCURIVOPS_WORKFLOW_PROPOSER_MODE": "offline_deterministic",
        "MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE": "configured_roots",
        "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS": json.dumps({"github_repository_id:555": str(root)}),
        "MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR": str(base),
    }
    state = SimpleNamespace()
    composition = compose_workflow_runtime(state, env=env)
    assert composition["contract_version"] == "m40a.composition.v1"
    assert composition["evidence_mode"] == "managed_investigation"
    assert composition["lease_seconds"] == 120
    assert composition["proposer_mode"] == "offline_deterministic"
    assert composition["offline_proposer"] is True
    assert composition["live_model_enabled"] is False
    assert composition["source_resolver_mode"] == "configured_roots"
    assert composition["validation_contract_revision"].startswith("vc_")
    assert composition["validation_tool_ids"] == ["python-pytest"]
    assert composition["validation_isolation"]["available"] is False
    assert composition["validation_isolation"]["mode"] == "fail_closed"
    assert composition["write_execution_enabled"] is False
    assert composition["github_writes_disabled"] is True
    assert state.workflow_evidence_mode == "managed_investigation"
    assert state.workflow_lease_seconds == 120
    assert state.workflow_validation_contract.tool("python-pytest")
    assert isinstance(state.workflow_validation_isolation_backend, FailClosedIsolationBackend)
    assert state.workflow_validation_isolation_backend.probe()["available"] is False
    assert callable(state.workflow_proposer_factory)
    assert callable(state.workflow_source_resolver)
    assert Path(state.workflow_workspace_base_dir).is_dir()


def test_create_app_composes_from_env_at_normal_startup(tmp_path: Path, monkeypatch):
    import foundation.app as app_module

    root = tmp_path / "repo"
    root.mkdir()
    base = tmp_path / "wf_base"
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_EVIDENCE_MODE", "managed_investigation")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_LEASE_SECONDS", "180")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_PROPOSER_MODE", "offline_scripted_fixture")
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_SOURCE_RESOLVER_MODE", "configured_roots")
    monkeypatch.setenv(
        "MERCURIVOPS_WORKFLOW_SOURCE_ROOTS", json.dumps({"github_repository_id:555": str(root)})
    )
    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_WORKSPACE_BASE_DIR", str(base))
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'm40a.db'}")
    try:
        assert app.state.workflow_evidence_mode == "managed_investigation"
        assert app.state.workflow_lease_seconds == 180
        assert app.state.workflow_validation_contract.contract_revision.startswith("vc_")
        assert app.state.workflow_validation_isolation_backend.probe()["available"] is False
        assert app.state.workflow_composition["proposer_mode"] == "offline_scripted_fixture"
        assert app.state.workflow_composition["write_execution_enabled"] is False
        assert callable(app.state.workflow_proposer_factory)
        assert callable(app.state.workflow_source_resolver)
    finally:
        bind = getattr(app.state.database, "kw", {}).get("bind")
        if bind is not None:
            bind.dispose()


def test_create_app_fails_closed_on_invalid_workflow_env(tmp_path: Path, monkeypatch):
    import foundation.app as app_module

    monkeypatch.setenv("MERCURIVOPS_WORKFLOW_EVIDENCE_MODE", "invalid_mode")
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    with pytest.raises(WorkflowConfigurationError):
        app_module.create_app(database_url=f"sqlite:///{tmp_path / 'bad.db'}")


def test_configured_roots_resolver_is_server_bound_and_tenant_scoped(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    resolver = _configured_roots_resolver({"github_repository_id:555": str(root)})
    repo = SimpleNamespace(workspace_id="ws_1", github_id=555, name="acme/calculator", full_name="acme/calculator")
    assert resolver(workspace_id="ws_1", project_id="proj_1", repository=repo, repository_record_id="r1", github_repository_id=555) == str(root)
    assert resolver(workspace_id="ws_2", project_id="proj_1", repository=repo, repository_record_id="r1", github_repository_id=555) is None
    assert resolver(workspace_id="ws_1", project_id="proj_1", repository=SimpleNamespace(workspace_id="ws_1", github_id=999, name="x"), repository_record_id="r1", github_repository_id=999) is None
    # Client-supplied path kwargs are ignored entirely.
    assert resolver(workspace_id="ws_1", project_id="proj_1", repository=repo, repository_record_id="r1", github_repository_id=555, path=str(tmp_path)) == str(root)


def test_local_directory_grant_resolver_fails_closed_when_revoked_expired_or_cross_tenant(tmp_path: Path):
    root = tmp_path / "grant_repo"
    root.mkdir()
    canonical = os.path.realpath(root)
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    now = 100000
    with Session(engine) as db:
        db.add_all(
            [
                Workspace(id="ws_1", organization_id="org_1", name="W1"),
                Workspace(id="ws_2", organization_id="org_1", name="W2"),
                EnrolledDevice(
                    id="dev_1",
                    workspace_id="ws_1",
                    enrolled_by="user_1",
                    display_name="Dev",
                    os_family="windows",
                    arch="x86_64",
                    agent_version="1",
                    session_hash="h",
                    session_expires_at=now + 10000,
                    last_seen_at=now,
                    created_at=now,
                    status="online",
                ),
                EnrolledDevice(
                    id="dev_revoked",
                    workspace_id="ws_1",
                    enrolled_by="user_1",
                    display_name="Dev2",
                    os_family="windows",
                    arch="x86_64",
                    agent_version="1",
                    session_hash="h2",
                    session_expires_at=now + 10000,
                    last_seen_at=now,
                    created_at=now,
                    status="revoked",
                ),
                LocalDirectoryGrant(
                    id="grant_1",
                    device_id="dev_1",
                    workspace_id="ws_1",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["read","list"]',
                    expires_at=now + 10000,
                    revoked=False,
                    created_at=now,
                ),
                LocalDirectoryGrant(
                    id="grant_revoked",
                    device_id="dev_1",
                    workspace_id="ws_1",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["read"]',
                    expires_at=now + 10000,
                    revoked=True,
                    created_at=now,
                ),
                LocalDirectoryGrant(
                    id="grant_expired",
                    device_id="dev_1",
                    workspace_id="ws_1",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["read"]',
                    expires_at=now - 1,
                    revoked=False,
                    created_at=now,
                ),
                LocalDirectoryGrant(
                    id="grant_no_ops",
                    device_id="dev_1",
                    workspace_id="ws_1",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["write"]',
                    expires_at=now + 10000,
                    revoked=False,
                    created_at=now,
                ),
                LocalDirectoryGrant(
                    id="grant_bad_device",
                    device_id="dev_revoked",
                    workspace_id="ws_1",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["read"]',
                    expires_at=now + 10000,
                    revoked=False,
                    created_at=now,
                ),
                LocalDirectoryGrant(
                    id="grant_other_ws",
                    device_id="dev_1",
                    workspace_id="ws_2",
                    project_id="proj_1",
                    canonical_root=canonical,
                    allowed_ops_json='["read"]',
                    expires_at=now + 10000,
                    revoked=False,
                    created_at=now,
                ),
            ]
        )
        db.commit()

        def add_source(grant_id: str, workspace_id: str = "ws_1", project_id: str = "proj_1", source_id: str = "src_1"):
            db.query(ProjectSourceRecord).delete()
            db.add(
                ProjectSourceRecord(
                    id=source_id,
                    project_id=project_id,
                    workspace_id=workspace_id,
                    source_type="local_directory",
                    label="local",
                    local_grant_id=grant_id,
                    created_at=now,
                    updated_at=now,
                )
            )
            db.commit()

        resolver = _local_directory_grants_resolver()
        repo = SimpleNamespace(workspace_id="ws_1", github_id=555, name="acme/calculator")

        def call(grant_id: str, workspace_id: str = "ws_1", project_id: str = "proj_1", repo_obj=repo, github_id=555):
            add_source(grant_id, workspace_id=workspace_id, project_id=project_id)
            return resolver(
                db=db,
                workspace_id=workspace_id,
                project_id=project_id,
                repository=repo_obj,
                repository_record_id="r1",
                github_repository_id=github_id,
            )

        # Use a stable fake clock by patching module time.time inside resolver via monkeypatch? Use real time check instead.
        import time as _time

        real_now = int(_time.time())
        for grant in db.query(LocalDirectoryGrant).all():
            grant.expires_at = real_now + 10000 if grant.id != "grant_expired" else real_now - 10
        db.query(EnrolledDevice).filter(EnrolledDevice.id == "dev_1").update({"session_expires_at": real_now + 10000})
        db.query(EnrolledDevice).filter(EnrolledDevice.id == "dev_revoked").update({"session_expires_at": real_now + 10000})
        db.commit()

        assert call("grant_1") == canonical
        assert call("grant_revoked") is None
        assert call("grant_expired") is None
        assert call("grant_no_ops") is None
        assert call("grant_bad_device") is None
        assert call("grant_other_ws") is None
        assert call("grant_1", workspace_id="ws_2", repo_obj=SimpleNamespace(workspace_id="ws_2", github_id=555, name="x")) is None
        assert call("grant_1", repo_obj=SimpleNamespace(workspace_id="ws_1", github_id=555, name="x"), github_id=999) is None
    engine.dispose()


def test_workspace_credential_resolver_uses_server_side_unseal_without_logging():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            [
                Workspace(id="ws_1", organization_id="org_1", name="W1", model_key="legacy-openai-sealed"),
                WorkspaceProviderKey(workspace_id="ws_1", provider="openai", ciphertext="provider-openai-sealed"),
                WorkspaceProviderKey(workspace_id="ws_1", provider="groq", ciphertext="provider-groq-sealed"),
            ]
        )
        db.commit()
        seen: list[str] = []

        def unseal(value: str) -> str:
            seen.append(value)
            return f"plain:{value}"

        resolver = build_workspace_credential_resolver(unseal)
        assert resolver(db, "ws_1", "openai") == "plain:provider-openai-sealed"
        assert resolver(db, "ws_1", "groq") == "plain:provider-groq-sealed"
        assert resolver(db, "ws_1", "missing") is None
        assert resolver(db, "ws_other", "openai") is None
        db.add(Workspace(id="ws_2", organization_id="org_1", name="W2", model_key="legacy2"))
        db.commit()
        assert resolver(db, "ws_2", "openai") == "plain:legacy2"
        assert resolver(db, "ws_2", "groq") is None
        assert seen == ["provider-openai-sealed", "provider-groq-sealed", "legacy2"]
    engine.dispose()
