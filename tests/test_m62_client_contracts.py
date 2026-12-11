"""M62 Gate C: shared-client surface is present in the actual FastAPI/OpenAPI schema."""

from __future__ import annotations

from foundation import app as app_module


def _spec(tmp_path):
    app = app_module.create_app(f"sqlite:///{tmp_path / 'm62_contracts.sqlite3'}")
    return app.openapi(), app


def _has(paths, fragment, method):
    for path, methods in paths.items():
        if fragment in path and method in {name.lower() for name in methods}:
            return True
    return False


def test_shared_client_routes_present(tmp_path):
    spec, _app = _spec(tmp_path)
    paths = spec["paths"]
    # Mage governed workflow surface consumed by the shared client.
    assert _has(paths, "/mage/executions", "post")       # prepare proposal
    assert _has(paths, "/mage/executions", "get")        # list operations
    assert _has(paths, "/approve", "post")
    assert _has(paths, "/enqueue", "post")
    assert _has(paths, "/execute", "post")
    assert _has(paths, "/mage/proposals", "get")
    assert _has(paths, "/mage/connections", "post")
    assert _has(paths, "/grants", "post")
    assert _has(paths, "/execution-grants", "post")
    assert _has(paths, "/pipelines", "get")
    assert _has(paths, "/chat", "post")


def test_shared_client_contract_fields(tmp_path):
    spec, _app = _spec(tmp_path)
    text = str(spec)
    # Enqueue body contract fields.
    assert "operation_id" in text
    assert "trigger_token" in text
    # Chat body carries authoritative project + runtime toggle.
    assert "use_agent_runtime" in text
    assert "project_id" in text
