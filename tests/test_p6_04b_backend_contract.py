"""P6-04 backend connection-contract regression tests for v3.1 generic self-service connections."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import (
    AuditEvent,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
)
from foundation.v3 import (
    GENERIC_SELF_SERVICE_PROVIDER_METADATA,
    UniversalCredentialBroker,
)
from foundation.v3.connection_broker import SelfServiceConnectionView

API = "/api/v1"
PASSWORD = "disposable-p6-04b-password"
ORIGIN = {"Origin": application.ORIGIN}
SECRET = "p6-04b-synthetic-secret-value"
INVALID_RESPONSE = {"detail": "One or more request fields are invalid."}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE", "COMPOSIO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    vault = tmp_path / "vault"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    db_url = f"sqlite:///{(tmp_path / 'p6_04b.sqlite3').as_posix()}"
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        reg = client.post(API + "/auth/register", json={"email": "p6-04b@example.test", "password": PASSWORD})
        assert reg.status_code == 201, reg.text
        wid = client.post(API + "/workspaces", json={"name": "P6-04B Workspace"}).json()["id"]
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            vault=vault,
            db_url=db_url,
            base=f"{API}/workspaces/{wid}",
            email="p6-04b@example.test",
        )


def _body(provider_id, *, secret=None, resources=None, route=None, auth_strategy=None, **extra):
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA[provider_id]
    body = {
        "provider_id": provider_id,
        "display_name": f"P6-04B {provider_id}",
        "ownership_scope": "PERSONAL",
        "route": meta["route"] if route is None else route,
    }
    if secret is not None:
        body["secret"] = secret
    if resources is not None:
        body["resources"] = resources
    if auth_strategy is not None:
        body["auth_strategy"] = auth_strategy
    body.update(extra)
    return body


def _broker_records(env):
    path = env.vault / "broker_records.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _db_counts(env):
    with env.app.state.database() as db:
        return (
            len(list(db.scalars(select(SelfServiceConnectionRecord)))),
            len(list(db.scalars(select(ResourceGrantRecord)))),
            len(list(db.scalars(select(AuditEvent)))),
            len(list(db.scalars(select(AuditEvent).where(AuditEvent.action == "connection.v31.create")))),
        )


def _assert_rejected_without_side_effects(env, body, *, secret_markers=()):
    counts_before = _db_counts(env)
    records_before = _broker_records(env)
    response = env.client.post(env.base + "/connections/v31", json=body)
    assert response.status_code == 422, response.text
    assert response.json() == INVALID_RESPONSE
    for marker in secret_markers:
        assert marker not in response.text
    assert _db_counts(env) == counts_before
    assert counts_before[3] == 0
    records_after = _broker_records(env)
    assert records_after == records_before
    assert not records_after
    with env.app.state.database() as db:
        for event in db.scalars(select(AuditEvent)):
            for marker in secret_markers:
                assert marker not in event.action
                assert marker not in event.target
                assert marker not in event.detail


def test_github_without_secret_rejected_without_broker_db_or_audit_side_effects(env):
    body = _body("github", resources=["org/repo"])
    _assert_rejected_without_side_effects(env, body)
    path = env.vault / "broker_records.json"
    assert not path.exists()
    with env.app.state.database() as db:
        assert db.scalars(select(SelfServiceConnectionRecord)).all() == []
        assert db.scalars(select(ResourceGrantRecord)).all() == []
        assert db.scalars(select(AuditEvent).where(AuditEvent.action == "connection.v31.create")).all() == []


def test_ssh_with_secret_but_no_resource_rejected_without_side_effects(env):
    ssh_secret = "p6-04b-ssh-secret-value"
    body = _body("ssh", secret=ssh_secret, resources=[])
    _assert_rejected_without_side_effects(env, body, secret_markers=(ssh_secret,))
    assert _broker_records(env) is None


def test_local_agent_contract_enforcement(env):
    local_secret = "p6-04b-local-agent-secret"
    _assert_rejected_without_side_effects(
        env,
        _body("local_agent", secret=local_secret),
        secret_markers=(local_secret,),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("local_agent", resources=["host:/srv/app"]),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("local_agent", route="DIRECT_PROVIDER"),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("local_agent", route="FUTURE_ISOLATED_WORKER"),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("local_agent", auth_strategy="github_app"),
    )

    response = env.client.post(env.base + "/connections/v31", json=_body("local_agent"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["provider_id"] == "local_agent"
    assert data["route"] == "LOCAL_AGENT"
    assert data["auth_strategy"] == "device_enrollment"
    assert data["status"] == "AUTHENTICATION_REQUIRED"
    assert data["credential_ref"] is None
    assert data["credential_version"] is None
    assert data["authorized_resources"] == []
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, data["connection_id"])
        assert row is not None
        assert row.route == "LOCAL_AGENT"
        assert row.credential_ref is None
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        assert view.route == "LOCAL_AGENT"
        assert view.credential_ref is None
        assert view.credential_version is None
        assert db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == data["connection_id"],
        )).all() == []
    assert _broker_records(env) is None


def test_mcp_contract_enforcement(env):
    mcp_secret = "p6-04b-mcp-secret"
    _assert_rejected_without_side_effects(
        env,
        _body("mcp", secret=mcp_secret),
        secret_markers=(mcp_secret,),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("mcp", resources=["mcp://internal"]),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("mcp", route="LOCAL_AGENT"),
    )

    response = env.client.post(env.base + "/connections/v31", json=_body("mcp"))
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["provider_id"] == "mcp"
    assert data["route"] == "DIRECT_PROVIDER"
    assert data["auth_strategy"] == "reviewed_mcp_stdio"
    assert data["status"] == "AUTHENTICATION_REQUIRED"
    assert data["credential_ref"] is None
    assert data["credential_version"] is None
    assert data["authorized_resources"] == []
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, data["connection_id"])
        assert row is not None
        assert row.route == "DIRECT_PROVIDER"
        assert row.credential_ref is None
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        assert view.route == "DIRECT_PROVIDER"
        assert view.credential_ref is None
        assert db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == data["connection_id"],
        )).all() == []
    assert _broker_records(env) is None


def test_route_mismatch_rejected_without_side_effects(env):
    route_secret = "p6-04b-route-secret"
    _assert_rejected_without_side_effects(
        env,
        _body("github", secret=route_secret, resources=["org/repo"], route="LOCAL_AGENT"),
        secret_markers=(route_secret,),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("github", secret=route_secret, resources=["org/repo"], route="FUTURE_ISOLATED_WORKER"),
        secret_markers=(route_secret,),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("ssh", secret="p6-04b-ssh-route-secret", resources=["host:/srv"], route="LOCAL_AGENT"),
        secret_markers=("p6-04b-ssh-route-secret",),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("gitlab", secret="p6-04b-gitlab-route-secret", resources=["acme/app"], route="FUTURE_ISOLATED_WORKER"),
        secret_markers=("p6-04b-gitlab-route-secret",),
    )


def test_blank_secret_and_blank_or_oversized_resources_rejected(env):
    for blank_secret in ("", "   ", "\t\n "):
        _assert_rejected_without_side_effects(
            env,
            _body("github", secret=blank_secret, resources=["org/repo"]),
        )
    for blank_resources in ([], ["   "], [""], ["org/repo", "  "]):
        _assert_rejected_without_side_effects(
            env,
            _body("ssh", secret="p6-04b-ssh-blank-resource-secret", resources=blank_resources),
            secret_markers=("p6-04b-ssh-blank-resource-secret",),
        )
    _assert_rejected_without_side_effects(
        env,
        _body("github", secret="p6-04b-github-blank-resource-secret", resources=["   "]),
        secret_markers=("p6-04b-github-blank-resource-secret",),
    )
    _assert_rejected_without_side_effects(
        env,
        _body("ssh", secret="p6-04b-ssh-long-resource-secret", resources=["x" * 201]),
        secret_markers=("p6-04b-ssh-long-resource-secret",),
    )


@pytest.mark.parametrize(
    "provider_id,strategy,secret,resources",
    [
        ("github", "api_token", "p6-04b-invalid-github-secret", ["org/repo"]),
        ("gitlab", "oauth2_pkce", "p6-04b-invalid-gitlab-secret", ["acme/app"]),
        ("jenkins", "api_token", "p6-04b-invalid-jenkins-secret", ["job/ci"]),
        ("azure_devops", "azure_workload_federation", "p6-04b-invalid-ado-secret", ["acme/project"]),
        ("container_registry", "aws_sts_external_id", "p6-04b-invalid-registry-secret", ["ghcr.io/acme/api"]),
        ("ssh", "private_key_brokered", "p6-04b-invalid-ssh-secret", ["host:/srv"]),
        ("local_agent", "github_app", None, None),
        ("mcp", "device_enrollment", None, None),
    ],
)
def test_invalid_strategy_combos_rejected_without_side_effects(env, provider_id, strategy, secret, resources):
    body = _body(provider_id, secret=secret, resources=resources, auth_strategy=strategy)
    markers = (secret,) if secret else ()
    _assert_rejected_without_side_effects(env, body, secret_markers=markers)


@pytest.mark.parametrize("provider_id", list(GENERIC_SELF_SERVICE_PROVIDER_METADATA))
def test_all_generic_providers_valid_contract_persists(env, provider_id):
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA[provider_id]
    secret_supported = meta["fields"]["secret"]["supported"]
    resource_supported = meta["fields"]["resource"]["supported"]
    secret = SECRET if secret_supported else None
    resources = ["demo-resource"] if resource_supported else None
    body = _body(provider_id, secret=secret, resources=resources)
    response = env.client.post(env.base + "/connections/v31", json=body)
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    data = response.json()
    assert data["provider_id"] == provider_id
    assert data["route"] == meta["route"]
    assert data["auth_strategy"] == meta["canonical_auth_strategy"]
    assert data["authorized_resources"] == (["demo-resource"] if resource_supported else [])
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, data["connection_id"])
        assert row is not None
        assert row.provider_id == provider_id
        assert row.route == meta["route"]
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        assert view.route == meta["route"]
        assert view.auth_strategy == meta["canonical_auth_strategy"]
        grants = db.scalars(select(ResourceGrantRecord).where(
            ResourceGrantRecord.connection_id == data["connection_id"],
        )).all()
        audits = db.scalars(select(AuditEvent).where(
            AuditEvent.workspace_id == env.wid,
            AuditEvent.action == "connection.v31.create",
        )).all()
        assert len(audits) == 1
        assert SECRET not in audits[0].detail
        assert SECRET not in audits[0].target
        if secret_supported:
            assert data["status"] == "CONNECTED"
            assert data["health_status"] == "healthy"
            assert data["credential_version"] == 1
            assert row.credential_ref
            assert row.status == "CONNECTED"
            assert view.credential_ref == row.credential_ref
            assert view.credential_version == 1
            broker = UniversalCredentialBroker(str(env.vault))
            assert broker.credential_version(
                row.credential_ref, workspace_id=env.wid, owner_id=row.owner_id,
                connection_id=row.id, provider_id=provider_id,
            ) == 1
            raw_records = (env.vault / "broker_records.json").read_text(encoding="utf-8")
            assert SECRET not in raw_records
            records = json.loads(raw_records)
            assert any(record.get("connection_id") == row.id for record in records.values())
        else:
            assert data["status"] == "AUTHENTICATION_REQUIRED"
            assert data["health_status"] == "unknown"
            assert data["credential_version"] is None
            assert row.credential_ref is None
            assert view.credential_ref is None
            assert view.credential_version is None
            assert _broker_records(env) is None
        if resource_supported:
            assert len(grants) == 1
            assert grants[0].resource_id == "demo-resource"
            assert grants[0].status == "ACTIVE"
            assert view.authorized_resources == ["demo-resource"]
        else:
            assert grants == []
            assert view.authorized_resources == []

    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    assert SECRET not in listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == data["connection_id"])
    assert item["provider_id"] == provider_id
    assert item["route"] == meta["route"]
    assert item["auth_strategy"] == meta["canonical_auth_strategy"]
