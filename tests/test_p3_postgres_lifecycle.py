"""PostgreSQL-backed P3 lifecycle and restore-generation quarantine qualification."""
import os
import subprocess
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from sqlalchemy import update

from foundation.account_routes import account_access_token
from foundation.store import SelfServiceConnectionRecord, database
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
    monkeypatch.setenv("MERCURIVOPS_PUBLIC_API", "http://127.0.0.1:8100")
    upgrade(engine)
    seed(factory)
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))

    cred_ref = broker.store_secret(
        workspace_id="w1", owner_id="u1", connection_id="conn_pg_p3",
        provider_id="github",
        plaintext_secret=AccountToken(
            access_token="old-access",
            refresh_token="old-refresh",
            expires_at=int(time.time()) - 10,
        ).model_dump_json(),
    )
    view = SelfServiceConnectionView(
        connection_id="conn_pg_p3", provider_id="github", display_name="PG GitHub",
        owner_id="u1", workspace_id="w1", ownership_scope="PERSONAL",
        auth_strategy="oauth2_pkce", external_account_id="gh_999",
        credential_ref=cred_ref, status="CONNECTED", credential_version=1,
    )
    with factory.begin() as db:
        db.add(SelfServiceConnectionRecord(
            id="conn_pg_p3", workspace_id="w1", owner_id="u1", provider_id="github",
            ownership_scope="PERSONAL", route="DIRECT_PROVIDER", credential_ref=cred_ref,
            status="CONNECTED", revision=1, connection_json=view.model_dump_json(), updated_at=int(time.time()),
        ))

    # 1. Invalid grant from provider during refresh fails closed without fallback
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
            cred_ref, workspace_id="w1", owner_id="u1",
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


def test_postgres_actual_snapshot_restore_quarantines_previously_valid_authority(pg, tmp_path, monkeypatch):
    engine, factory = pg
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    upgrade(engine)
    seed(factory)
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))

    cred_ref = broker.store_secret(
        workspace_id="w1", owner_id="u1", connection_id="conn_pg_snap",
        provider_id="github",
        plaintext_secret=AccountToken(
            access_token="valid-before-backup",
            refresh_token="refresh-before-backup",
            expires_at=int(time.time()) + 3600,
        ).model_dump_json(),
    )
    view = SelfServiceConnectionView(
        connection_id="conn_pg_snap", provider_id="github", display_name="Snap GitHub",
        owner_id="u1", workspace_id="w1", ownership_scope="PERSONAL",
        auth_strategy="oauth2_pkce", external_account_id="gh_snap",
        credential_ref=cred_ref, status="CONNECTED", credential_version=1,
    )
    with factory.begin() as db:
        db.add(SelfServiceConnectionRecord(
            id="conn_pg_snap", workspace_id="w1", owner_id="u1", provider_id="github",
            ownership_scope="PERSONAL", route="DIRECT_PROVIDER", credential_ref=cred_ref,
            status="CONNECTED", revision=1, connection_json=view.model_dump_json(), updated_at=int(time.time()),
        ))

    # 1. Original authority is valid
    _, secret = broker.resolve_for_execution(
        cred_ref, workspace_id="w1", owner_id="u1",
        connection_id="conn_pg_snap", provider_id="github", expected_version=1,
    )
    assert "valid-before-backup" in secret

    # 2. Capture actual PostgreSQL snapshot via pg_dump in the authorized container
    container = os.getenv("MERCURIVOPS_TEST_POSTGRES_CONTAINER", "mercurivops-r11-postgres")
    source_db = engine.url.database
    dump = subprocess.run(
        ["docker", "exec", container, "pg_dump", "-U", engine.url.username or "mercurivops", source_db],
        capture_output=True, text=True, check=True,
    )

    # 3. Revoke authority & advance out-of-DB recovery generation
    broker.revoke_secret(cred_ref, workspace_id="w1", owner_id="u1")
    broker.advance_recovery_generation(reason="post_revocation_restore")

    # 4. Restore the older snapshot into a new isolated disposable database
    restored_db = "mvo_p3_restored_" + uuid4().hex[:12]
    admin, _ = database(os.environ["MERCURIVOPS_TEST_POSTGRES"])
    dsn = admin.url.render_as_string(hide_password=False).replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(restored_db)))
    try:
        subprocess.run(
            ["docker", "exec", "-i", container, "psql", "-U", engine.url.username or "mercurivops", restored_db],
            input=dump.stdout, text=True, capture_output=True, check=True,
        )
        restored_engine, restored_factory = database(admin.url.set(database=restored_db))
        try:
            # Restored DB row still claims CONNECTED/v1, but broker fails closed!
            with restored_factory() as rdb:
                restored_row = rdb.get(SelfServiceConnectionRecord, "conn_pg_snap")
                assert restored_row.status == "CONNECTED"
            with pytest.raises(PermissionError):
                broker.resolve_for_execution(
                    cred_ref, workspace_id="w1", owner_id="u1",
                    connection_id="conn_pg_snap", provider_id="github", expected_version=1,
                )
        finally:
            restored_engine.dispose()
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(restored_db)))
        admin.dispose()
