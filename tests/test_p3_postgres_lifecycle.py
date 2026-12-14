"""PostgreSQL-backed P3 lifecycle and restore-generation quarantine qualification."""
import time

import httpx
import pytest
from sqlalchemy import update

from foundation.account_routes import account_access_token
from foundation.store import SelfServiceConnectionRecord
from foundation.v3.account_oauth import AccountToken
from foundation.v3.connection_broker import SelfServiceConnectionView, UniversalCredentialBroker
from services.migrate_database import upgrade
from tests.test_r11_postgres import pg as pg
from tests.test_r11_postgres import seed

pytestmark = pytest.mark.postgres


def test_postgres_revoke_during_refresh_never_reactivates_and_restore_quarantines(pg, tmp_path, monkeypatch):
    engine, factory = pg
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    monkeypatch.setenv("GITHUB_APP_CLIENT_ID", "client_pg")
    monkeypatch.setenv("GITHUB_APP_CLIENT_SECRET", "secret_pg")
    upgrade(engine)
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))

    with factory.begin() as db:
        seed(db, workspace_id="ws_pg_p3", user_id="usr_pg_p3", repository_id="repo_pg_p3", role="owner")
        cred_ref = broker.store_secret(
            workspace_id="ws_pg_p3", owner_id="usr_pg_p3", connection_id="conn_pg_p3",
            provider_id="github",
            plaintext_secret=AccountToken(
                access_token="old-access",
                refresh_token="old-refresh",
                expires_at=int(time.time()) - 10,
            ).model_dump_json(),
        )
        view = SelfServiceConnectionView(
            connection_id="conn_pg_p3", provider_id="github", display_name="PG GitHub",
            owner_id="usr_pg_p3", workspace_id="ws_pg_p3", ownership_scope="PERSONAL",
            auth_strategy="oauth2_pkce", external_account_id="gh_999",
            credential_ref=cred_ref, status="CONNECTED", credential_version=1,
        )
        db.add(SelfServiceConnectionRecord(
            id="conn_pg_p3", workspace_id="ws_pg_p3", owner_id="usr_pg_p3", provider_id="github",
            ownership_scope="PERSONAL", route="DIRECT_PROVIDER", credential_ref=cred_ref,
            status="CONNECTED", revision=1, connection_json=view.model_dump_json(), updated_at=int(time.time()),
        ))

    # 1. Invalid grant from provider during refresh fails closed without fallback
    from types import SimpleNamespace
    app_invalid = SimpleNamespace(state=SimpleNamespace(
        account_oauth_transport=httpx.MockTransport(lambda req: httpx.Response(400, json={"error": "invalid_grant"}))
    ))
    with factory() as db:
        row = db.get(SelfServiceConnectionRecord, "conn_pg_p3")
        with pytest.raises(Exception) as exc_info:
            account_access_token(app_invalid, factory, broker, row)
        assert exc_info.value.status_code == 409

    # 2. Restore-generation quarantine: simulate DB snapshot remaining CONNECTED while out-of-DB recovery epoch advances
    broker.advance_recovery_generation(reason="pg_snapshot_restore")
    with pytest.raises(PermissionError, match="RESTORE_QUARANTINED"):
        broker.resolve_for_execution(
            cred_ref, workspace_id="ws_pg_p3", owner_id="usr_pg_p3",
            connection_id="conn_pg_p3", provider_id="github", expected_version=1,
        )

    # 3. Revoked DB connection cannot be refreshed even with valid provider response
    with factory.begin() as db:
        db.execute(update(SelfServiceConnectionRecord).where(SelfServiceConnectionRecord.id == "conn_pg_p3").values(status="REVOKED"))
    app_valid = SimpleNamespace(state=SimpleNamespace(
        account_oauth_transport=httpx.MockTransport(lambda req: httpx.Response(200, json={
            "access_token": "new-tok", "refresh_token": "new-ref", "expires_in": 3600
        }))
    ))
    with factory() as db:
        row = db.get(SelfServiceConnectionRecord, "conn_pg_p3")
        with pytest.raises(Exception) as exc_info2:
            account_access_token(app_valid, factory, broker, row)
        assert exc_info2.value.status_code == 409
