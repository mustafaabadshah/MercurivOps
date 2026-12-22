"""P6-04 regression tests: authoritative provider/auth-strategy contract for v3.1 self-service connections."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation import app as application
from foundation.store import Member, OrganizationMember, SelfServiceConnectionRecord, User, Workspace
from foundation.v3 import (
    AUTH_STRATEGY_REGISTRY,
    DEDICATED_PROVIDER_AUTH_STRATEGIES,
    GENERIC_SELF_SERVICE_PROVIDER_METADATA,
    canonical_generic_auth_strategy,
    generic_provider_metadata,
    resolve_generic_auth_strategy,
    validate_generic_provider_contract,
)
from foundation.v3.connection_broker import SelfServiceConnectionView

API = "/api/v1"
PASSWORD = "disposable-p6-04-password"
ORIGIN = {"Origin": application.ORIGIN}
SECRET = "p6-04-disposable-secret"
ROTATED_SECRET = "p6-04-disposable-rotated-secret"
_OMIT = object()

GENERIC_CANONICAL = [
    (provider_id, meta["canonical_auth_strategy"])
    for provider_id, meta in GENERIC_SELF_SERVICE_PROVIDER_METADATA.items()
]

EXPECTED_CANONICAL = {
    "github": "github_app",
    "gitlab": "api_token",
    "jenkins": "jenkins_api_token",
    "azure_devops": "api_token",
    "container_registry": "api_token",
    "ssh": "api_token",
    "local_agent": "device_enrollment",
    "mcp": "reviewed_mcp_stdio",
}

INVALID_GENERIC_COMBOS = [
    ("gitlab", "github_app"),
    ("azure_devops", "github_app"),
    ("container_registry", "github_app"),
    ("ssh", "github_app"),
    ("local_agent", "github_app"),
    ("mcp", "github_app"),
    ("github", "jenkins_api_token"),
    ("github", "kubernetes_token"),
    ("github", "reviewed_mcp_stdio"),
    ("github", "oauth2_pkce"),
    ("github", "composio_managed"),
    ("github", "api_token"),
    ("github", "device_enrollment"),
    ("github", "unknown_strategy"),
    ("gitlab", "oauth2_pkce"),
    ("gitlab", "composio_managed"),
    ("gitlab", "jenkins_api_token"),
    ("gitlab", "reviewed_mcp_stdio"),
    ("gitlab", "unknown_strategy"),
    ("jenkins", "github_app"),
    ("jenkins", "api_token"),
    ("jenkins", "oauth2_pkce"),
    ("azure_devops", "oauth2_pkce"),
    ("azure_devops", "azure_workload_federation"),
    ("container_registry", "oauth2_pkce"),
    ("container_registry", "aws_sts_external_id"),
    ("local_agent", "api_token"),
    ("local_agent", "aws_sts_external_id"),
    ("local_agent", "composio_managed"),
    ("mcp", "api_token"),
    ("mcp", "device_enrollment"),
    ("mcp", "kubernetes_token"),
    ("ssh", "aws_sts_external_id"),
    ("ssh", "private_key_brokered"),
    ("ssh", "device_local_key"),
    ("ssh", "password_brokered"),
    ("ssh", "unknown_strategy"),
    ("gitlab", ""),
]


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE", "COMPOSIO_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    db_url = f"sqlite:///{(tmp_path / 'p6_04.sqlite3').as_posix()}"
    app = application.create_app(db_url)
    with TestClient(app, headers=ORIGIN, raise_server_exceptions=False) as client:
        reg = client.post(API + "/auth/register", json={"email": "p6-04@example.test", "password": PASSWORD})
        assert reg.status_code == 201
        wid = client.post(API + "/workspaces", json={"name": "P6-04 Workspace"}).json()["id"]
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            base=f"{API}/workspaces/{wid}",
            email="p6-04@example.test",
            db_url=db_url,
        )


def _create(env, provider_id, auth_strategy=_OMIT, *, secret=_OMIT, resources=_OMIT, display_name=None, **extra):
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA.get(provider_id)
    body = {
        "provider_id": provider_id,
        "display_name": display_name or f"P6-04 {provider_id}",
        "ownership_scope": "PERSONAL",
        "route": meta["route"] if meta else "DIRECT_PROVIDER",
    }
    if secret is _OMIT:
        if meta and meta["fields"]["secret"]["supported"]:
            body["secret"] = SECRET
    elif secret is not None:
        body["secret"] = secret
    if resources is _OMIT:
        if meta and meta["fields"]["resource"]["supported"]:
            body["resources"] = ["demo-resource"]
    elif resources is not None:
        body["resources"] = resources
    if auth_strategy is not _OMIT:
        body["auth_strategy"] = auth_strategy
    body.update(extra)
    return env.client.post(env.base + "/connections/v31", json=body)


def _persisted(env, connection_id):
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id)
        assert row is not None
        return SelfServiceConnectionView.model_validate_json(row.connection_json), row


@pytest.mark.parametrize("provider_id,expected_strategy", GENERIC_CANONICAL)
def test_valid_generic_provider_strategy_accepted_and_persisted(env, provider_id, expected_strategy):
    meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA[provider_id]
    response = _create(env, provider_id, expected_strategy)
    assert response.status_code == 200, response.text
    assert SECRET not in response.text
    data = response.json()
    assert data["provider_id"] == provider_id
    assert data["auth_strategy"] == expected_strategy
    assert data["route"] == meta["route"]
    secret_supported = meta["fields"]["secret"]["supported"]
    resource_supported = meta["fields"]["resource"]["supported"]
    if secret_supported:
        assert data["status"] == "CONNECTED"
        assert data["credential_ref"]
        assert data["credential_version"] == 1
    else:
        assert data["status"] == "AUTHENTICATION_REQUIRED"
        assert data["credential_ref"] is None
        assert data["credential_version"] is None
    assert data["authorized_resources"] == (["demo-resource"] if resource_supported else [])

    view, row = _persisted(env, data["connection_id"])
    assert view.auth_strategy == expected_strategy
    assert row.provider_id == provider_id
    assert row.route == meta["route"]
    assert view.route == meta["route"]
    assert view.authorized_resources == (["demo-resource"] if resource_supported else [])

    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == data["connection_id"])
    assert item["auth_strategy"] == expected_strategy
    assert item["route"] == meta["route"]


@pytest.mark.parametrize("provider_id,strategy", INVALID_GENERIC_COMBOS)
def test_invalid_provider_strategy_rejected_422_and_not_persisted(env, provider_id, strategy):
    response = _create(env, provider_id, strategy, display_name="P6-04 invalid")
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": "One or more request fields are invalid."}
    assert SECRET not in response.text
    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200
    assert listing.json()["connections"] == []
    with env.app.state.database() as db:
        assert db.scalars(select(SelfServiceConnectionRecord)).all() == []


@pytest.mark.parametrize("provider_id,expected_strategy", GENERIC_CANONICAL)
def test_omitted_auth_strategy_derives_canonical_strategy(env, provider_id, expected_strategy):
    assert expected_strategy == EXPECTED_CANONICAL[provider_id]
    response = _create(env, provider_id)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["auth_strategy"] == expected_strategy
    view, _ = _persisted(env, data["connection_id"])
    assert view.auth_strategy == expected_strategy


def test_explicit_null_strategy_derives_canonical_and_blank_is_rejected(env):
    derived = _create(env, "gitlab", None, display_name="P6-04 null strategy")
    assert derived.status_code == 200, derived.text
    assert derived.json()["auth_strategy"] == "api_token"

    blank = _create(env, "gitlab", "", display_name="P6-04 blank strategy")
    assert blank.status_code == 422

    unknown_provider = _create(env, "unknown_provider", "api_token", display_name="P6-04 provider")
    assert unknown_provider.status_code == 422


def test_metadata_endpoint_returns_authoritative_contract_and_checks_membership(env):
    validate_generic_provider_contract()
    response = env.client.get(env.base + "/connections/v31/providers")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data == {"providers": generic_provider_metadata()}
    providers = data["providers"]
    assert [item["provider_id"] for item in providers] == list(GENERIC_SELF_SERVICE_PROVIDER_METADATA)
    assert {item["provider_id"]: item["canonical_auth_strategy"] for item in providers} == EXPECTED_CANONICAL

    for item in providers:
        provider_id = item["provider_id"]
        meta = GENERIC_SELF_SERVICE_PROVIDER_METADATA[provider_id]
        assert item["display_name"] == meta["display_name"]
        assert item["category"] == meta["category"]
        assert item["description"] == meta["description"]
        assert item["auth_hint"] == meta["auth_hint"]
        assert item["canonical_auth_strategy"] == meta["canonical_auth_strategy"]
        assert item["allowed_auth_strategies"] == list(meta["allowed_auth_strategies"])
        assert item["route"] == meta["route"]
        assert item["fields"] == {
            field_name: {
                "supported": bool(field["supported"]),
                "required": bool(field["required"]),
                "placeholder": field["placeholder"],
            }
            for field_name, field in meta["fields"].items()
        }
        assert set(item["fields"]) == {"secret", "resource"}
        assert resolve_generic_auth_strategy(provider_id, None) == item["canonical_auth_strategy"]
        assert resolve_generic_auth_strategy(provider_id, item["canonical_auth_strategy"]) == item["canonical_auth_strategy"]
        assert canonical_generic_auth_strategy(provider_id) == item["canonical_auth_strategy"]
        registry = AUTH_STRATEGY_REGISTRY.get(item["canonical_auth_strategy"])
        if registry is not None:
            assert registry["provider"] == provider_id
        for reserved in ("oauth2_pkce", "composio_managed", "aws_sts_external_id", "unknown_strategy"):
            with pytest.raises(ValueError):
                resolve_generic_auth_strategy(provider_id, reserved)

    by_provider = {item["provider_id"]: item for item in providers}
    assert by_provider["local_agent"]["route"] == "LOCAL_AGENT"
    assert by_provider["local_agent"]["fields"]["secret"]["supported"] is False
    assert by_provider["local_agent"]["fields"]["resource"]["supported"] is False
    assert by_provider["mcp"]["fields"]["secret"]["supported"] is False
    assert by_provider["mcp"]["fields"]["resource"]["supported"] is False
    assert by_provider["ssh"]["fields"]["resource"]["required"] is True
    assert by_provider["gitlab"]["fields"]["secret"]["required"] is True

    anonymous = TestClient(env.app, headers=ORIGIN)
    assert anonymous.get(env.base + "/connections/v31/providers").status_code in {401, 403}

    outsider = TestClient(env.app, headers=ORIGIN)
    reg = outsider.post(API + "/auth/register", json={"email": "p6-04-outsider@example.test", "password": PASSWORD})
    assert reg.status_code == 201
    assert outsider.get(env.base + "/connections/v31/providers").status_code in {403, 404}

    member = TestClient(env.app, headers=ORIGIN)
    reg_member = member.post(API + "/auth/register", json={"email": "p6-04-member@example.test", "password": PASSWORD})
    assert reg_member.status_code == 201
    with env.app.state.database.begin() as db:
        member_id = db.scalar(select(User.id).where(User.identity == "email:p6-04-member@example.test"))
        organization_id = db.scalar(select(Workspace.organization_id).where(Workspace.id == env.wid))
        db.add(Member(workspace_id=env.wid, user_id=member_id, role="member"))
        db.add(OrganizationMember(organization_id=organization_id, user_id=member_id, role="member"))
    member_response = member.get(env.base + "/connections/v31/providers")
    assert member_response.status_code == 200, member_response.text
    assert member_response.json() == data


def test_reserved_and_dedicated_strategies_are_not_generically_creatable(env):
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["github"]) == {"oauth2_pkce", "composio_managed"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["gitlab"]) == {"oauth2_pkce"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["aws"]) == {"aws_sts_external_id"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["azure_cloud"]) == {"azure_workload_federation"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["gcp"]) == {"gcp_workload_federation"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["kubernetes"]) == {"kubernetes_token"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["mage"]) == {"mage_api_key"}
    assert set(DEDICATED_PROVIDER_AUTH_STRATEGIES["ssh"]) == {
        "private_key_brokered", "device_local_key", "password_brokered",
    }
    for provider_id, meta in GENERIC_SELF_SERVICE_PROVIDER_METADATA.items():
        for strategy in ("oauth2_pkce", "composio_managed"):
            response = _create(env, provider_id, strategy, display_name="P6-04 reserved")
            assert response.status_code == 422, f"{provider_id}/{strategy}: {response.text}"
        for dedicated in DEDICATED_PROVIDER_AUTH_STRATEGIES.get(provider_id, ()):
            assert dedicated not in meta["allowed_auth_strategies"]
            with pytest.raises(ValueError):
                resolve_generic_auth_strategy(provider_id, dedicated)


@pytest.mark.parametrize(
    "provider_id,strategy",
    [
        ("github", "github_app"),
        ("gitlab", "api_token"),
        ("jenkins", "jenkins_api_token"),
        ("azure_devops", "api_token"),
    ],
)
def test_valid_strategy_rotation_and_list_remain_valid(env, provider_id, strategy):
    created = _create(env, provider_id, strategy, display_name=f"P6-04 rotate {provider_id}")
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    rotated = env.client.post(
        f"{env.base}/connections/v31/{connection_id}/rotate",
        json={"new_secret": ROTATED_SECRET},
    )
    assert rotated.status_code == 200, rotated.text
    assert ROTATED_SECRET not in rotated.text
    assert rotated.json()["secret_version"] == 2
    assert rotated.json()["credential_version"] == 2

    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(entry for entry in listing.json()["connections"] if entry["connection_id"] == connection_id)
    assert item["auth_strategy"] == strategy
    assert item["credential_version"] == 2
    assert item["revision"] == 3
    assert "credential_ref" in item
    assert SECRET not in listing.text and ROTATED_SECRET not in listing.text
