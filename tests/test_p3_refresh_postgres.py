"""Independent-process refresh settlement; real PostgreSQL row lock and durable broker."""
import os
import subprocess
import sys
import time

import pytest
from sqlalchemy import text

from foundation.store import SelfServiceConnectionRecord
from foundation.v3.account_oauth import AccountToken
from foundation.v3.connection_broker import SelfServiceConnectionView, UniversalCredentialBroker
from services.migrate_database import upgrade
from tests.test_r11_postgres import pg as pg
from tests.test_r11_postgres import seed

pytestmark = pytest.mark.postgres

WORKER = r'''
import os,time
from pathlib import Path
from types import SimpleNamespace
import httpx
from foundation.account_routes import account_access_token
from foundation.store import database,SelfServiceConnectionRecord
from foundation.v3.connection_broker import UniversalCredentialBroker
directory=Path(os.environ['P3_REFRESH_DIR'])
engine,factory=database(os.environ['P3_REFRESH_DATABASE'])
broker=UniversalCredentialBroker(str(directory/'vault'))
def provider(request):
    if request.method=='POST':
        with (directory/'exchange').open('xb') as record:record.write(b'one-use refresh consumed')
        deadline=time.monotonic()+45
        while not (directory/'release').exists():
            if time.monotonic()>deadline:raise RuntimeError('Controlled refresh barrier expired')
            time.sleep(.05)
        return httpx.Response(200,json={'access_token':'p3-refreshed-controlled','refresh_token':'p3-rotated-controlled','token_type':'bearer','expires_in':3600})
    return httpx.Response(200,json={'id':101,'login':'controlled-refresh-account'})
app=SimpleNamespace(state=SimpleNamespace(account_oauth_transport=httpx.MockTransport(provider)))
(directory/('ready-'+os.environ['P3_REFRESH_WORKER'])).write_text('ready')
deadline=time.monotonic()+45
while not (directory/'start').exists():
    if time.monotonic()>deadline:raise RuntimeError('Controlled start barrier expired')
    time.sleep(.05)
with factory() as db:
    row=db.get(SelfServiceConnectionRecord,'p3-refresh-account')
    value=account_access_token(app,factory,broker,row)
    assert value=='p3-refreshed-controlled'
engine.dispose()
print('REFRESH_SETTLED')
'''


def wait_for(condition, seconds=45):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            pytest.fail("Independent refresh barrier did not settle")
        time.sleep(.05)


def test_two_processes_consume_rotating_refresh_once_under_postgres_lock(pg, tmp_path, monkeypatch):
    engine, factory = pg
    monkeypatch.setenv("MERCURIVOPS_PERSISTENCE_MODE", "test")
    upgrade(engine)
    seed(factory)
    broker = UniversalCredentialBroker(str(tmp_path / "vault"))
    token = AccountToken(access_token="p3-expired-controlled", refresh_token="p3-initial-controlled", expires_at=1)
    ref = broker.store_secret(workspace_id="w1", owner_id="u1", connection_id="p3-refresh-account",
                              provider_id="github", plaintext_secret=token.model_dump_json())
    view = SelfServiceConnectionView(connection_id="p3-refresh-account", workspace_id="w1", owner_id="u1",
        provider_id="github", display_name="Controlled", external_account_id="101", auth_strategy="oauth2_pkce",
        status="CONNECTED", credential_ref=ref, credential_version=1)
    with factory.begin() as db:
        db.add(SelfServiceConnectionRecord(id=view.connection_id, workspace_id="w1", owner_id="u1", provider_id="github",
            status="CONNECTED", credential_ref=ref, connection_json=view.model_dump_json(), updated_at=1))
    url = engine.url.update_query_dict({"application_name": "p3_refresh_worker"})
    environment = {**os.environ, "P3_REFRESH_DIR": str(tmp_path),
        "P3_REFRESH_DATABASE": url.render_as_string(hide_password=False),
        "GITHUB_APP_CLIENT_ID": "controlled-client", "GITHUB_APP_CLIENT_SECRET": "controlled-client-secret",
        "MERCURIVOPS_PUBLIC_API": "http://127.0.0.1:8100"}
    processes = []
    try:
        for index in range(2):
            processes.append(subprocess.Popen([sys.executable, "-c", WORKER], env={**environment, "P3_REFRESH_WORKER": str(index)},
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        wait_for(lambda: all((tmp_path / f"ready-{index}").exists() for index in range(2)))
        (tmp_path / "start").write_text("start")
        wait_for(lambda: (tmp_path / "exchange").exists())
        def blocked_writer():
            with engine.connect() as db:
                return db.scalar(text("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
                    "AND application_name='p3_refresh_worker' AND wait_event_type='Lock'")) >= 1
        wait_for(blocked_writer)
        (tmp_path / "release").write_text("release")
        for process in processes:
            stdout, stderr = process.communicate(timeout=45)
            assert process.returncode == 0, stderr
            assert stdout.strip() == "REFRESH_SETTLED"
        with factory() as db:
            current = SelfServiceConnectionView.model_validate_json(db.get(SelfServiceConnectionRecord, view.connection_id).connection_json)
            assert current.credential_version == 2
        assert broker.credential_version(ref, workspace_id="w1", owner_id="u1", connection_id=view.connection_id, provider_id="github") == 2
        with pytest.raises(PermissionError):
            broker.resolve_for_execution(ref, workspace_id="w1", owner_id="u1", connection_id=view.connection_id,
                                         provider_id="github", expected_version=1)
    finally:
        (tmp_path / "release").write_text("release")
        (tmp_path / "start").write_text("start")
        for process in processes:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=15)
