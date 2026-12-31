"""Focused P7.3 correction regression tests (offline, zero live calls).

C2 - Exact 64-bit GitHub run IDs as decimal strings with unsafe numeric rejection.
C4 - Rotation-state reconciliation dependency restored and fail-closed.
C5 - Broker-owned connections resolve vaulted tokens and fail closed.
"""

from __future__ import annotations

import logging
import time
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select

import foundation.app as app_module
from foundation.store import (
    EngineeringWorkflowRunRecord,
    Project,
    ProjectSourceRecord,
    Repository,
    ResourceGrantRecord,
    SelfServiceConnectionRecord,
    User,
)
from foundation.v3.connection_broker import (
    CredentialRotationPending,
    ResourceGrantView,
    SelfServiceConnectionView,
    UniversalCredentialBroker,
)
from foundation.v3.workflow_integration import (
    READ_OP,
    WorkflowIntegrationError,
    normalize_start_payload,
    normalize_workflow_run_id,
)
from foundation.v3.workflow_routes import WorkflowStartBody
from tests.test_p7_1_workflow_integration import _bootstrap, _make_app, _make_git_repo, _wf_url

FAILED_RUN_ID = 9_007_199_254_741_001  # > 2^53
REPO_ID = FAILED_RUN_ID
FULL_NAME = "octo-org/p73-correction-repo"
INSTALL_ID = 4242
BROKER_SECRET = "ghp_brokerp73disposablesecret9f2c8a7b6d5e"
INITIAL_SECRET = "p73c4-disposable-initial-secret"
ROTATED_SECRET = "p73c4-disposable-rotated-secret-2"
ROTATED_SECRET_2 = "p73c4-disposable-rotated-secret-3"


@pytest.fixture(autouse=True)
def _offline_env(monkeypatch):
    for key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "OMNIROUTE_API_KEY",
        "MERCURIVOPS_CUSTOM_CHAT_ENDPOINT",
        "MERCURIVOPS_PERSISTENCE_MODE",
        "MERCURIVOPS_DATABASE",
    ):
        monkeypatch.delenv(key, raising=False)


def _forbid_broker_resolve(monkeypatch):
    calls: list[dict] = []

    def _spy(self, *args, **kwargs):
        calls.append({"args": [str(a) for a in args], "kwargs": sorted(kwargs)})
        raise AssertionError("vault broker must not be touched for this path")

    monkeypatch.setattr(UniversalCredentialBroker, "resolve_for_execution", _spy)
    return calls


def _forbid_live_client(monkeypatch):
    calls: list[dict] = []

    def _spy(*args, **kwargs):
        calls.append({"args": [str(a) for a in args], "kwargs": sorted(kwargs)})
        raise AssertionError("live GitHub client must not be constructed for this path")

    monkeypatch.setattr(app_module, "LiveGitHubClient", _spy)
    return calls


# ---------------------------------------------------------------------------
# C2 - Exact 64-bit run IDs
# ---------------------------------------------------------------------------


def test_c2_normalize_run_id_rejects_unsafe_numeric_and_malformed_values():
    assert normalize_workflow_run_id(None) is None
    assert normalize_workflow_run_id(str(FAILED_RUN_ID)) == str(FAILED_RUN_ID)
    assert normalize_workflow_run_id("1") == "1"
    assert normalize_workflow_run_id("9" * 64) == "9" * 64
    assert normalize_workflow_run_id(123) == "123"
    assert normalize_workflow_run_id(9_007_199_254_740_991) == "9007199254740991"

    invalid = [
        FAILED_RUN_ID,  # unsafe integer > 2^53 - 1
        0,
        -1,
        True,
        False,
        1.0,
        "0",
        "001",
        "",
        " 123",
        "123 ",
        "+123",
        "-123",
        "1.23",
        "123abc",
        "1" * 65,
        [],
        {},
    ]
    for raw in invalid:
        with pytest.raises(WorkflowIntegrationError) as excinfo:
            normalize_workflow_run_id(raw)
        assert excinfo.value.status_code == 422, raw
        assert excinfo.value.code == "INVALID_RUN_ID", raw

    normalized = normalize_start_payload({"run_id": str(FAILED_RUN_ID)})
    assert normalized["run_id"] == str(FAILED_RUN_ID)
    with pytest.raises(WorkflowIntegrationError) as excinfo:
        normalize_start_payload({"run_id": FAILED_RUN_ID})
    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "INVALID_RUN_ID"


def test_c2_workflow_start_body_preserves_exact_string_and_rejects_unsafe_numeric():
    parsed = WorkflowStartBody(run_id=str(FAILED_RUN_ID))
    assert parsed.run_id == str(FAILED_RUN_ID)
    assert isinstance(parsed.run_id, str)
    assert WorkflowStartBody(run_id=123).run_id == "123"

    for bad in (FAILED_RUN_ID, "0", "001", "1" * 65, True, 1.5, "-7", ""):
        with pytest.raises(ValidationError):
            WorkflowStartBody(run_id=bad)


def test_c2_api_rejects_unsafe_numeric_and_malformed_run_ids(broker_ctx, monkeypatch):
    app = broker_ctx.app
    client = broker_ctx.client
    ctx = broker_ctx.ctx
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)

    bad_payloads = [
        {"run_id": FAILED_RUN_ID},
        {"run_id": "0"},
        {"run_id": "001"},
        {"run_id": "1e3"},
        {"run_id": "-5"},
        {"run_id": "+5"},
        {"run_id": 1.5},
        {"run_id": True},
        {"run_id": "1" * 65},
    ]
    for index, payload in enumerate(bad_payloads):
        resp = client.post(
            broker_ctx.base,
            headers={**ctx.headers, "Idempotency-Key": f"bad-run-id-{index}"},
            json={"objective": "Invalid run id must be rejected", **payload},
        )
        assert resp.status_code == 422, (payload, resp.status_code, resp.text)
        assert resp.status_code < 500
    assert broker_calls == []
    assert live_calls == []
    with app.state.database() as db:
        rows = db.scalars(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
            )
        ).all()
        assert rows == []


# ---------------------------------------------------------------------------
# C4 - Rotation-state reconciliation dependency and fail-closed behavior
# ---------------------------------------------------------------------------


def _configure_c4_env(tmp_path, monkeypatch):
    for key in ("GITHUB_APP", "GITLAB_OAUTH"):
        monkeypatch.setenv(f"{key}_CLIENT_ID", "controlled-registration")
        monkeypatch.setenv(f"{key}_CLIENT_SECRET", "controlled-client-credential")
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    vault = tmp_path / "vault_c4"
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(vault))
    for key in ("MERCURIVOPS_PERSISTENCE_MODE", "MERCURIVOPS_DATABASE"):
        monkeypatch.delenv(key, raising=False)
    db_url = f"sqlite:///{(tmp_path / 'p73_corr_c4.sqlite3').as_posix()}"
    return vault, db_url


@pytest.fixture
def c4_env(tmp_path, monkeypatch):
    vault, db_url = _configure_c4_env(tmp_path, monkeypatch)
    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}, raise_server_exceptions=False) as client:
        reg = client.post(
            "/api/v1/auth/register",
            json={"email": "p73-corr-c4@example.test", "password": "P73-Corr-Password!1"},
        )
        assert reg.status_code == 201, reg.text
        ws = client.post("/api/v1/workspaces", json={"name": "P7.3 Correction C4"})
        assert ws.status_code == 201, ws.text
        wid = ws.json()["id"]
        with app.state.database.begin() as db:
            user_id = db.scalar(
                select(User.id).where(User.identity == "email:p73-corr-c4@example.test")
            )
        yield SimpleNamespace(
            app=app,
            client=client,
            wid=wid,
            user_id=user_id,
            vault=vault,
            base=f"/api/v1/workspaces/{wid}",
        )


def _create_c4_connection(env, *, secret: str = INITIAL_SECRET):
    return env.client.post(
        env.base + "/connections/v31",
        json={
            "provider_id": "jenkins",
            "display_name": "P7.3 correction C4 connection",
            "ownership_scope": "PERSONAL",
            "auth_strategy": "jenkins_api_token",
            "resources": ["https://jenkins.example.test/job/p73-correction"],
            "secret": secret,
        },
    )


def _rotate_c4(env, connection_id: str, secret: str, **extra):
    body = {"new_secret": secret}
    body.update(extra)
    return env.client.post(f"{env.base}/connections/v31/{connection_id}/rotate", json=body)


def _c4_state(env, connection_id: str):
    with env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        assert row is not None
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        return SimpleNamespace(
            row_status=row.status,
            row_revision=row.revision,
            credential_ref=row.credential_ref,
            view=view,
        )


def _c4_list_item(env, connection_id: str):
    listing = env.client.get(env.base + "/connections/v31")
    assert listing.status_code == 200, listing.text
    item = next(
        entry
        for entry in listing.json()["connections"]
        if entry["connection_id"] == connection_id
    )
    return listing, item


def test_c4_rotation_lifecycle_reconcile_and_stale_expected_version(c4_env, caplog):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]
    assert created.json()["credential_version"] == 1
    assert created.json()["revision"] == 1
    assert INITIAL_SECRET not in created.text

    rotated = _rotate_c4(c4_env, connection_id, ROTATED_SECRET, expected_version=1)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json() == {
        "connection_id": connection_id,
        "secret_version": 2,
        "credential_version": 2,
        "revision": 3,
    }
    state = _c4_state(c4_env, connection_id)
    assert state.view.credential_version == 2
    assert state.view.revision == state.row_revision == 3
    assert state.view.status == "CONNECTED"
    assert state.view.health_status == "healthy"
    assert state.view.rotation_pending is None

    listing, item = _c4_list_item(c4_env, connection_id)
    assert item["credential_version"] == 2
    assert item["revision"] == 3
    assert item["status"] == "CONNECTED"

    stale = _rotate_c4(c4_env, connection_id, ROTATED_SECRET_2, expected_version=1)
    assert stale.status_code == 409, stale.text
    assert stale.status_code < 500
    after_stale = _c4_state(c4_env, connection_id)
    assert after_stale.view.credential_version == 2
    assert after_stale.view.revision == after_stale.row_revision == 3
    assert after_stale.view.rotation_pending is None

    combined = created.text + rotated.text + listing.text + stale.text + caplog.text
    for secret in (INITIAL_SECRET, ROTATED_SECRET, ROTATED_SECRET_2):
        assert secret not in combined


def test_c4_revoked_and_missing_credential_fail_closed_without_broker_calls(
    c4_env, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    with c4_env.app.state.database() as db:
        row = db.get(SelfServiceConnectionRecord, connection_id, populate_existing=True)
        view = SelfServiceConnectionView.model_validate_json(row.connection_json)
        view.status = "REVOKED"
        view.health_status = "revoked"
        view.revoked_at = "2026-12-17T00:00:00Z"
        row.status = "REVOKED"
        row.connection_json = view.model_dump_json()
        db.commit()

    missing_id = "conn_p73c4_missing_credential"
    missing_view = SelfServiceConnectionView(
        connection_id=missing_id,
        provider_id="jenkins",
        display_name="Seeded missing credential",
        owner_id=c4_env.user_id,
        workspace_id=c4_env.wid,
        auth_strategy="jenkins_api_token",
        credential_ref=None,
        credential_version=None,
        status="AUTHENTICATION_REQUIRED",
        health_status="unknown",
        revision=1,
    )
    with c4_env.app.state.database.begin() as db:
        db.add(
            SelfServiceConnectionRecord(
                id=missing_id,
                workspace_id=c4_env.wid,
                owner_id=c4_env.user_id,
                provider_id="jenkins",
                credential_ref=None,
                status="AUTHENTICATION_REQUIRED",
                revision=1,
                connection_json=missing_view.model_dump_json(),
                updated_at=1,
            )
        )

    broker_calls: list[str] = []

    def _forbid(name):
        def _raised(self, *args, **kwargs):
            broker_calls.append(name)
            raise AssertionError(f"broker.{name} must not be called")

        return _raised

    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", _forbid("rotate_secret"))
    monkeypatch.setattr(
        UniversalCredentialBroker, "credential_version", _forbid("credential_version")
    )

    revoked_rotate = _rotate_c4(c4_env, connection_id, "p73c4-must-not-store")
    assert revoked_rotate.status_code == 409, revoked_rotate.text
    missing_rotate = _rotate_c4(c4_env, missing_id, "p73c4-must-not-store-missing")
    assert missing_rotate.status_code == 409, missing_rotate.text
    assert broker_calls == []

    listing, revoked_item = _c4_list_item(c4_env, connection_id)
    _, missing_item = _c4_list_item(c4_env, missing_id)
    assert revoked_item["status"] == "REVOKED"
    assert revoked_item["health_status"] == "revoked"
    assert missing_item["status"] == "AUTHENTICATION_REQUIRED"
    assert missing_item["credential_version"] is None
    assert missing_item["rotation_pending"] is None
    assert broker_calls == []
    combined = revoked_rotate.text + missing_rotate.text + listing.text + caplog.text
    assert INITIAL_SECRET not in combined
    assert "p73c4-must-not-store" not in combined


def test_c4_unavailable_broker_fails_closed_degraded_and_secret_free(
    c4_env, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    created = _create_c4_connection(c4_env)
    assert created.status_code == 200, created.text
    connection_id = created.json()["connection_id"]

    secret_message = "vault backend unavailable super-secret-token-xyz"
    broker_calls: list[str] = []

    def _version_boom(self, *args, **kwargs):
        broker_calls.append("credential_version")
        raise RuntimeError(secret_message)

    def _rotate_forbidden(self, *args, **kwargs):
        broker_calls.append("rotate_secret")
        raise AssertionError("rotate_secret must not be called when version state is unavailable")

    def _resolve_forbidden(self, *args, **kwargs):
        broker_calls.append("resolve_for_execution")
        raise AssertionError("resolve_for_execution must not be called for rotation failure")

    monkeypatch.setattr(UniversalCredentialBroker, "credential_version", _version_boom)
    monkeypatch.setattr(UniversalCredentialBroker, "rotate_secret", _rotate_forbidden)
    monkeypatch.setattr(
        UniversalCredentialBroker, "resolve_for_execution", _resolve_forbidden
    )

    rotated = _rotate_c4(c4_env, connection_id, ROTATED_SECRET, expected_version=1)
    assert rotated.status_code == 409, rotated.text
    assert rotated.status_code < 500
    assert secret_message not in rotated.text
    assert ROTATED_SECRET not in rotated.text
    assert INITIAL_SECRET not in rotated.text
    assert "rotate_secret" not in broker_calls
    assert "resolve_for_execution" not in broker_calls
    assert "credential_version" in broker_calls

    state = _c4_state(c4_env, connection_id)
    assert state.row_status == "DEGRADED"
    assert state.view.status == "DEGRADED"
    assert state.view.health_status == "degraded"
    assert state.view.rotation_pending is None
    assert state.view.credential_version == 1
    assert state.row_revision == 2
    assert state.view.revision == 2

    listing, item = _c4_list_item(c4_env, connection_id)
    assert item["status"] == "DEGRADED"
    assert item["health_status"] == "degraded"
    assert item["credential_version"] == 1
    assert "v31.credential.reconcile_unavailable" in caplog.text
    combined = rotated.text + listing.text + caplog.text
    assert secret_message not in combined
    assert INITIAL_SECRET not in combined
    assert ROTATED_SECRET not in combined
    assert "rotate_secret" not in broker_calls
    assert "resolve_for_execution" not in broker_calls


# ---------------------------------------------------------------------------
# C5 - Frozen allowlist and write boundary
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# C5 - Broker-owned GitHub connections continue to resolve vault tokens
# ---------------------------------------------------------------------------


@pytest.fixture
def broker_ctx(tmp_path, monkeypatch):
    repo, head = _make_git_repo(tmp_path)
    monkeypatch.setenv("MERCURIVOPS_ENCRYPTION_KEY", Fernet.generate_key().decode())
    app = _make_app(
        tmp_path,
        monkeypatch,
        harness=None,
        proposer=None,
        source_root=repo,
        db_name="p73_corr_broker.db",
    )
    with TestClient(app) as client:
        ctx = _bootstrap(
            client,
            email="corr-broker@example.com",
            workspace_name="P7.3 Correction Broker",
            project_name="Correction Broker Project",
        )
        conn_id = "conn_broker_gh"
        broker = UniversalCredentialBroker(str(tmp_path / "vault"))
        cred_ref = broker.store_secret(
            workspace_id=ctx.ws_id,
            owner_id=ctx.user_id,
            connection_id=conn_id,
            provider_id="github",
            plaintext_secret=BROKER_SECRET,
        )
        assert cred_ref.startswith("cred_")
        res_id = f"github-repository:{INSTALL_ID}:{REPO_ID}"
        grant_id = f"rg_{conn_id}_{REPO_ID}"
        now = int(time.time())
        with app.state.database() as db:
            view = SelfServiceConnectionView(
                connection_id=conn_id,
                workspace_id=ctx.ws_id,
                owner_id=ctx.user_id,
                provider_id="github",
                ownership_scope="PERSONAL",
                auth_strategy="api_token",
                display_name="Broker-owned GitHub connection",
                credential_ref=cred_ref,
                credential_version=1,
                status="CONNECTED",
                health_status="healthy",
                verified_at=str(now),
                revision=1,
            )
            db.add(
                SelfServiceConnectionRecord(
                    id=conn_id,
                    workspace_id=ctx.ws_id,
                    owner_id=ctx.user_id,
                    provider_id="github",
                    ownership_scope="PERSONAL",
                    credential_ref=cred_ref,
                    status="CONNECTED",
                    revision=1,
                    connection_json=view.model_dump_json(),
                    updated_at=now,
                )
            )
            db.flush()
            gview = ResourceGrantView(
                grant_id=grant_id,
                connection_id=conn_id,
                workspace_id=ctx.ws_id,
                actor_id=ctx.user_id,
                provider_id="github",
                resource_id=res_id,
                resource_label=FULL_NAME,
                permitted_operations=[READ_OP],
                status="ACTIVE",
                subject_scope="USER",
                granted_by=ctx.user_id,
            )
            db.add(
                ResourceGrantRecord(
                    id=grant_id,
                    connection_id=conn_id,
                    workspace_id=ctx.ws_id,
                    actor_id=ctx.user_id,
                    resource_id=res_id,
                    status="ACTIVE",
                    grant_json=gview.model_dump_json(),
                    updated_at=now,
                )
            )
            repo_row = Repository(
                id="repo_corr_broker",
                workspace_id=ctx.ws_id,
                connected_by=ctx.user_id,
                github_id=REPO_ID,
                installation_id=INSTALL_ID,
                name=FULL_NAME,
                revoked=False,
                commit=head,
                head_epoch=0,
                needs_index=False,
                partial_index=False,
            )
            db.add(repo_row)
            db.flush()
            source = ProjectSourceRecord(
                id="src_corr_broker",
                project_id=ctx.project_id,
                workspace_id=ctx.ws_id,
                source_type="git_repository",
                label=FULL_NAME,
                provider="github",
                commit_sha=head,
                connection_id=conn_id,
                resource_id=res_id,
                local_grant_id=None,
                snapshot_json="[]",
                maturity="T3",
                stale=False,
                created_at=now,
                updated_at=now,
            )
            db.add(source)
            db.flush()
            project = db.get(Project, ctx.project_id)
            project.active_source_id = source.id
            project.updated_at = now
            db.commit()
        yield SimpleNamespace(
            app=app,
            client=client,
            ctx=ctx,
            repo=repo,
            head=head,
            base=_wf_url(ctx),
            conn_id=conn_id,
            cred_ref=cred_ref,
            res_id=res_id,
            grant_id=grant_id,
            repo_id="repo_corr_broker",
            source_id="src_corr_broker",
            vault_dir=tmp_path / "vault",
            broker=broker,
        )


def test_c5_broker_owned_connection_resolves_vault_token(broker_ctx, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    client = broker_ctx.client
    ctx = broker_ctx.ctx
    resolved: list[dict] = []
    original_resolve = UniversalCredentialBroker.resolve_for_execution

    def _spy_resolve(self, cred_ref, **kwargs):
        resolved.append({"cred_ref": cred_ref, **kwargs})
        return original_resolve(self, cred_ref, **kwargs)

    monkeypatch.setattr(UniversalCredentialBroker, "resolve_for_execution", _spy_resolve)
    client_calls: list[dict] = []

    class _FakeLiveGitHubClient:
        def __init__(self, *args, **kwargs):
            client_calls.append({"args": [str(a) for a in args], "kwargs": kwargs})

    monkeypatch.setattr(app_module, "LiveGitHubClient", _FakeLiveGitHubClient)

    resp = client.post(
        broker_ctx.base,
        headers={**ctx.headers, "Idempotency-Key": "broker-valid-1"},
        json={"objective": "Resolve broker-owned provider credentials", "run_id": str(FAILED_RUN_ID)},
    )
    # Provider resolution succeeded; the intentionally absent proposer fails closed next.
    assert resp.status_code == 409, resp.text
    assert resp.json()["code"] == "MODEL_PROVIDER_NOT_CONFIGURED"
    assert len(client_calls) == 1
    assert client_calls[0]["kwargs"].get("pat_token") == BROKER_SECRET
    assert len(resolved) == 1
    assert resolved[0]["cred_ref"] == broker_ctx.cred_ref
    assert resolved[0]["cred_ref"].startswith("cred_")
    assert resolved[0]["expected_version"] == 1
    assert resolved[0]["provider_id"] == "github"
    assert resolved[0]["connection_id"] == broker_ctx.conn_id
    assert resolved[0]["workspace_id"] == ctx.ws_id
    assert resolved[0]["owner_id"] == ctx.user_id
    assert BROKER_SECRET not in resp.text
    assert BROKER_SECRET not in caplog.text
    assert broker_ctx.cred_ref not in resp.text
    assert broker_ctx.cred_ref not in caplog.text


def _mutate_broker_case(app, ctx, broker_ctx, case: str) -> None:
    with app.state.database() as db:
        conn_row = db.get(SelfServiceConnectionRecord, broker_ctx.conn_id, populate_existing=True)
        grant_row = db.scalar(
            select(ResourceGrantRecord).where(
                ResourceGrantRecord.connection_id == broker_ctx.conn_id
            )
        )
        assert conn_row is not None and grant_row is not None
        view = SelfServiceConnectionView.model_validate_json(conn_row.connection_json)
        grant = ResourceGrantView.model_validate_json(grant_row.grant_json)
        if case == "revoked_connection":
            conn_row.status = "REVOKED"
            view.status = "REVOKED"
            view.health_status = "revoked"
            view.revoked_at = str(int(time.time()))
        elif case == "pending_rotation":
            view.rotation_pending = CredentialRotationPending(
                expected_version=1, rotation_id="rot_broker"
            )
        elif case == "revoked_grant":
            grant_row.status = "REVOKED"
            grant.status = "REVOKED"
        elif case == "expired_grant":
            grant.expires_at = int(time.time()) - 60
        elif case == "insufficient_scope":
            grant.permitted_operations = ["dispatch_workflow"]
        elif case == "missing_credential_ref":
            conn_row.credential_ref = None
            view.credential_ref = None
        elif case == "broker_unavailable":
            pass
        else:  # pragma: no cover
            raise AssertionError(case)
        conn_row.revision += 1
        view.revision = conn_row.revision
        conn_row.connection_json = view.model_dump_json()
        grant.revision += 1
        grant_row.grant_json = grant.model_dump_json()
        db.commit()


@pytest.mark.parametrize(
    "case,expected_status",
    [
        ("revoked_connection", 403),
        ("pending_rotation", 403),
        ("revoked_grant", 403),
        ("expired_grant", 403),
        ("insufficient_scope", 403),
        ("missing_credential_ref", 409),
        ("broker_unavailable", 403),
    ],
)
def test_c5_broker_owned_negative_cases_fail_closed(
    case, expected_status, broker_ctx, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    app = broker_ctx.app
    client = broker_ctx.client
    ctx = broker_ctx.ctx
    _mutate_broker_case(app, ctx, broker_ctx, case)
    broker_calls = _forbid_broker_resolve(monkeypatch)
    live_calls = _forbid_live_client(monkeypatch)
    secret_message = "vault backend unavailable super-secret-token-xyz"
    if case == "broker_unavailable":
        def _version_boom(self, *args, **kwargs):
            raise RuntimeError(secret_message)

        monkeypatch.setattr(UniversalCredentialBroker, "credential_version", _version_boom)
    caplog.clear()

    resp = client.post(
        broker_ctx.base,
        headers={**ctx.headers, "Idempotency-Key": f"broker-{case}"},
        json={"objective": "Must fail closed", "run_id": str(FAILED_RUN_ID)},
    )
    assert resp.status_code == expected_status, (case, resp.status_code, resp.text)
    assert resp.status_code < 500
    assert broker_calls == []
    assert live_calls == []
    assert BROKER_SECRET not in resp.text
    assert BROKER_SECRET not in caplog.text
    assert broker_ctx.cred_ref not in resp.text
    assert broker_ctx.cred_ref not in caplog.text
    if case == "broker_unavailable":
        assert secret_message not in resp.text
        assert secret_message not in caplog.text
        assert "v31.credential.reconcile_unavailable" in caplog.text
        assert "v31.credential.reconcile_blocked" in caplog.text
    with app.state.database() as db:
        rows = db.scalars(
            select(EngineeringWorkflowRunRecord).where(
                EngineeringWorkflowRunRecord.workspace_id == ctx.ws_id
            )
        ).all()
        assert rows == []
