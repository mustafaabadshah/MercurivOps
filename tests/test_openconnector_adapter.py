from __future__ import annotations

import httpx

from foundation.integrations.openconnector_adapter import (
    create_openconnector_connect_link,
    list_openconnector_auth_configs,
    list_openconnector_connections,
    probe_openconnector_health,
    resolve_integration_broker_config,
)


def test_without_a_provider_nothing_is_configured() -> None:
    cfg = resolve_integration_broker_config(environ={})
    assert cfg.provider == "none"
    assert cfg.self_hosted is False
    assert cfg.status == "not_configured"
    # The provider that was removed is refused by name, never used by accident.
    assert resolve_integration_broker_config(environ={"INTEGRATION_PROVIDER": "composio"}).status == "unsupported"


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


def test_openconnector_cloud_reports_not_self_hosted() -> None:
    cfg = resolve_integration_broker_config(environ={
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "https://api.openconnector.dev/",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_cloud_key",
    })
    pub = cfg.public()
    assert pub["provider"] == "openconnector"
    assert pub["base_url"] == "https://api.openconnector.dev"
    assert pub["credential_configured"] is True
    assert pub["self_hosted"] is False
    assert pub["status"] == "configured"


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
        "OPEN_CONNECTOR_BASE_URL": "https://api.openconnector.dev",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_key",
    }
    seen_paths: list[str] = []

    def _ok_handler(req: httpx.Request) -> httpx.Response:
        seen_paths.append(req.url.path)
        assert req.headers.get("x-api-key") == "oc_fake_key"
        return httpx.Response(200, json={"items": [], "total": 0})

    ok_transport = httpx.MockTransport(_ok_handler)
    res_ok = probe_openconnector_health(environ=env, transport=ok_transport)
    assert seen_paths == ["/api/v1/connections"]
    assert res_ok["reachable"] is True
    assert res_ok["http_status"] == 200
    assert res_ok["connections_total"] == 0

    err_transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"error": "unauthorized"}))
    res_err = probe_openconnector_health(environ=env, transport=err_transport)
    assert res_err["reachable"] is False
    assert res_err["status"] == "http_error"
    assert res_err["http_status"] == 401


def test_openconnector_auth_configs_connections_and_connect_link() -> None:
    env = {
        "INTEGRATION_PROVIDER": "openconnector",
        "OPEN_CONNECTOR_BASE_URL": "https://api.openconnector.dev",
        "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_key",
    }
    cfgs_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={
        "items": [
            {"id": "cfg_gh_1", "toolkit": "github", "name": "GitHub OAuth", "authMethodId": "github.oauth2", "status": "active", "clientSecret": "should_never_leak"},
            {"id": "cfg_sl_1", "toolkit": "slack", "name": "Slack", "status": "active"},
        ],
        "total": 2,
    }))
    cfgs = list_openconnector_auth_configs(toolkit="github", environ=env, transport=cfgs_transport)
    assert cfgs["ok"] is True
    assert len(cfgs["items"]) == 1
    assert cfgs["items"][0]["id"] == "cfg_gh_1"
    assert "should_never_leak" not in str(cfgs)

    conns_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={
        "items": [
            {"id": "conn_1", "toolkit": "github", "userId": "ws1:u1", "status": "ACTIVE"},
            {"id": "conn_2", "toolkit": "github", "userId": "ws2:u2", "status": "ACTIVE"},
        ],
        "total": 2,
    }))
    conns = list_openconnector_connections(toolkit="github", user_id="ws1:u1", environ=env, transport=conns_transport)
    assert conns["ok"] is True
    assert [c["id"] for c in conns["items"]] == ["conn_1"]

    link_ok_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={
        "url": "https://connect.openconnector.dev/link/abc",
        "linkId": "lnk_1",
        "connectionId": "conn_new",
    }))
    link_ok = create_openconnector_connect_link(toolkit="github", user_id="ws1:u1", auth_config_id="cfg_gh_1", scopes=["read:user", "repo"], environ=env, transport=link_ok_transport)
    assert link_ok["ok"] is True
    assert link_ok["url"] == "https://connect.openconnector.dev/link/abc"

    link_missing_transport = httpx.MockTransport(lambda req: httpx.Response(400, json={
        "code": "connector.authConfig.AUTH_CONFIG_REQUIRED",
        "message": "auth config is required for toolkit: github",
        "fix": "Create an Auth Config and connect with its authConfigId",
    }))
    link_missing = create_openconnector_connect_link(toolkit="github", user_id="ws1:u1", environ=env, transport=link_missing_transport)
    assert link_missing["ok"] is False
    assert link_missing["status"] == "auth_config_required"
    assert "Create an Auth Config" in (link_missing["fix"] or "")
