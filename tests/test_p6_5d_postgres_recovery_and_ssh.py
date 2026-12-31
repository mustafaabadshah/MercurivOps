"""P6.5D PostgreSQL P0-D recovery qualification & SSH contract closure tests."""
from __future__ import annotations

from tests.test_product_account_oauth import isolated as isolated
from tests.test_r11_postgres import pg as pg


def test_ssh_dedicated_strategies_and_legacy_separation(isolated):
    _app, owner, _other, _browser, base = isolated
    ws_id = base.split("/workspaces/")[1]

    # 1. private_key_brokered: missing key rejected (400/422), valid key persisted without exposing secret
    bad_pk = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.15", "port": 22, "username": "deploy",
        "auth_method": "private_key_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:testKey1",
    })
    assert bad_pk.status_code in (400, 422)

    pem_sentinel = "-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET_SENTINEL_KEY\n-----END OPENSSH PRIVATE KEY-----"
    ok_pk = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.34", "port": 22, "username": "deploy",
        "auth_method": "private_key_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
        "private_key_or_secret": pem_sentinel,
    })
    assert ok_pk.status_code == 200, ok_pk.text
    assert "SECRET_SENTINEL_KEY" not in ok_pk.text

    # 2. device_local_key: LOCAL_AGENT without enrolled device fails closed (409); DIRECT_BACKEND stores no server-side secret
    no_dev_dl = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.16", "port": 22, "username": "ops",
        "auth_method": "device_local_key", "route": "LOCAL_AGENT",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert no_dev_dl.status_code == 409

    ok_dl = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.36", "port": 22, "username": "ops",
        "auth_method": "device_local_key", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert ok_dl.status_code == 200, ok_dl.text
    assert ok_dl.json().get("auth_method") == "device_local_key"

    # 3. password_brokered: missing password rejected (400/422), valid password accepted without leak
    bad_pw = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "10.24.0.17", "port": 22, "username": "ops",
        "auth_method": "password_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
    })
    assert bad_pw.status_code in (400, 422)

    ok_pw = owner.post(f"/api/v1/workspaces/{ws_id}/ssh/connections", json={
        "host": "93.184.216.35", "port": 22, "username": "ops",
        "auth_method": "password_brokered", "route": "DIRECT_BACKEND",
        "authorized_root": "/srv/app", "algorithm": "ssh-ed25519",
        "fingerprint_sha256": "SHA256:m55ControlledHostKeyEd25519Fingerprint",
        "private_key_or_secret": "ssh-password-sentinel-999",
    })
    assert ok_pw.status_code == 200, ok_pw.text
    assert "ssh-password-sentinel-999" not in ok_pw.text

    # 4. Generic v3.1 ssh api_token is separate legacy record and does NOT appear in /ssh/connections
    legacy_ssh = owner.post(f"{base}/connections/v31", json={
        "provider_id": "ssh", "display_name": "Legacy SSH Token",
        "ownership_scope": "PERSONAL", "auth_strategy": "api_token",
        "secret": "legacy-ssh-token-1234", "resources": ["10.24.0.99:/srv/legacy"],
    })
    assert legacy_ssh.status_code == 200
    ssh_conns = owner.get(f"/api/v1/workspaces/{ws_id}/ssh/connections").json()["connections"]
    ssh_hosts = [c.get("host_identity", {}).get("host", c.get("host")) for c in ssh_conns]
    assert "10.24.0.99" not in ssh_hosts
    assert {"93.184.216.34", "93.184.216.36", "93.184.216.35"} <= set(ssh_hosts)
