from __future__ import annotations

import httpx

from foundation.integrations.openconnector_adapter import (
    probe_openconnector_health,
    resolve_integration_broker_config,
)


def test_default_provider_remains_composio() -> None:
    cfg = resolve_integration_broker_config(environ={})
    assert cfg.provider == "composio"
    assert cfg.self_hosted is False
    assert cfg.status == "not_configured"


def test_openconnector_config_lazy_and_secret_free() -> None:
    secret = "oc_fake_secret_value_12345"
    cfg = resolve_integration_broker_config(environ={
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "http://127.0.0.1:3001/",
        "OPEN_CONNECTOR_PROJECT_KEY": secret,
    })
    pub = cfg.public()
    assert pub["provider"] == "openconnector"
    assert pub["base_url"] == "http://127.0.0.1:3001"
    assert pub["credential_configured"] is True
    assert pub["self_hosted"] is True
    assert pub["status"] == "configured"
    assert secret not in str(pub)


def test_openconnector_rejects_invalid_url() -> None:
    cfg = resolve_integration_broker_config(environ={
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "ftp://user:pass@example.com",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_key",
    })
    assert cfg.status == "invalid_configuration"


def test_probe_openconnector_health_mock_transport() -> None:
    env = {
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "http://127.0.0.1:3001",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_key",
    }
    ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"status": "ok"}))
    res_ok = probe_openconnector_health(environ=env, transport=ok_transport)
    assert res_ok["reachable"] is True
    assert res_ok["http_status"] == 200

    err_transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"error": "unauthorized"}))
    res_err = probe_openconnector_health(environ=env, transport=err_transport)
    assert res_err["reachable"] is False
    assert res_err["status"] == "http_error"
    assert res_err["http_status"] == 401
