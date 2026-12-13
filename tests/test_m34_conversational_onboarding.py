from __future__ import annotations

import json
import time
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.agent_runtime.tool_adapter import (
    ToolRuntimeContext,
    build_governed_tools,
)
from foundation.v3 import (
    ConnectedDevice,
    CostLineItem,
    DirectoryGrant,
    LocalDirectorySandbox,
    LocalGrantError,
    estimate_architecture_cost,
    estimate_for_pipeline,
    parse_repository_url,
)
from foundation.v3.url_onboarding import extract_urls


def test_decimal_cost_engine_allowances_currency_and_unknowns():
    items = [
        CostLineItem(
            category="ci_execution",
            label="github_actions",
            quantity=Decimal(2500),
            included_allowance=Decimal(2000),
            unit_rate=Decimal("0.008"),
        ),
        CostLineItem(
            category="compute",
            label="vps",
            quantity=Decimal(1),
            unit_rate=Decimal("18.00"),
        ),
        CostLineItem(
            category="networking",
            label="egress",
            unit_rate=None,
            status="unknown",
        ),
    ]
    res = estimate_architecture_cost(items)
    # (2500 - 2000) * 0.008 = 4.00; 4.00 + 18.00 = 22.00
    assert res.monthly_total == "22.00"
    assert res.annual_total == "264.00"
    assert res.completeness == "partial"
    assert res.unknown_costs == ["networking:egress"]

    # Currency mismatch must raise ValueError
    with pytest.raises(ValueError):
        estimate_architecture_cost([
            CostLineItem(category="compute", label="a", currency="USD", unit_rate=Decimal(10)),
            CostLineItem(category="storage", label="b", currency="EUR", unit_rate=Decimal(5)),
        ])

    # Negative usage must fail validation
    with pytest.raises(ValueError):
        CostLineItem(category="compute", label="neg", quantity=Decimal(-1), unit_rate=Decimal(10))

    pipe_cost = estimate_for_pipeline("github_actions", "vps")
    assert Decimal(pipe_cost.monthly_total) > Decimal(0)


def test_url_extraction_and_non_root_rejection():
    urls = extract_urls("Check github.com/example/fullstack-app/ please")
    assert urls == ["https://github.com/example/fullstack-app"]
    parsed = parse_repository_url("https://github.com/example/fullstack-app.git/")
    assert parsed.full_name == "example/fullstack-app"

    with pytest.raises(ValueError):
        parse_repository_url("https://github.com/example/fullstack-app/issues/12")
    with pytest.raises(ValueError):
        parse_repository_url("https://github.com/example/fullstack-app/pull/5")


def test_persistent_project_and_followup_chat_reuse(tmp_path, monkeypatch):
    def fake_get(self, url, **_kw):
        if url.endswith("/repos/org/fullstack"):
            return httpx.Response(200, json={"default_branch": "main", "private": False}, request=httpx.Request("GET", url))
        if url.endswith("/branches/main"):
            return httpx.Response(200, json={"commit": {"sha": "rev999"}}, request=httpx.Request("GET", url))
        if "/git/trees/" in url:
            return httpx.Response(
                200,
                json={"tree": [
                    {"type": "blob", "path": "Dockerfile", "size": 40, "sha": "b1"},
                    {"type": "blob", "path": "requirements.txt", "size": 25, "sha": "b2"},
                ]},
                request=httpx.Request("GET", url),
            )
        if "Dockerfile" in url:
            return httpx.Response(200, text="FROM python:3.12-slim\nUSER app\n", request=httpx.Request("GET", url))
        if "requirements.txt" in url:
            return httpx.Response(200, text="fastapi\npytest\n", request=httpx.Request("GET", url))
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    db_url = f"sqlite:///{tmp_path / 'm34_proj.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "m34@example.com", "password": "correct-horse-battery-staple", "name": "M34 Owner"},
        )
        assert reg.status_code in (200, 201)
        ws_id = client.post("/workspaces", json={"name": "M34 Lab"}).json()["id"]
        assert client.put(f"/workspaces/{ws_id}/model", json={"provider": "local"}).status_code == 200

        # 1. First chat message pastes a GitHub URL directly
        c1 = client.post(
            f"/workspaces/{ws_id}/chat",
            json={"question": "Analyze https://github.com/org/fullstack", "mode": "ask"},
        )
        assert c1.status_code == 200
        assert "event: project" in c1.text
        assert "event: done" in c1.text

        projs = client.get(f"/workspaces/{ws_id}/projects").json()
        assert len(projs) == 1
        proj_id = projs[0]["id"]
        assert projs[0]["name"] == "org/fullstack"

        # 2. Follow-up chat without repeating URL reuses persisted project_id & snapshot
        c2 = client.post(
            f"/workspaces/{ws_id}/chat",
            json={"question": "What CI/CD configuration does it have?", "project_id": proj_id, "mode": "ask"},
        )
        assert c2.status_code == 200
        assert "Dockerfile" in c2.text or "requirements.txt" in c2.text

        # 3. Cross-workspace project access must be rejected
        ws2_id = client.post("/workspaces", json={"name": "Other WS"}).json()["id"]
        assert client.put(f"/workspaces/{ws2_id}/model", json={"provider": "local"}).status_code == 200
        assert client.get(f"/workspaces/{ws2_id}/projects/{proj_id}").status_code == 404


def test_deep_agent_v3_tools_and_local_unc_blocks(tmp_path):
    ctx = ToolRuntimeContext(
        workspace_id="ws-1",
        repository_id="proj-1",
        commit_sha="rev999",
        documents=[
            SimpleNamespace(path="Dockerfile", text="FROM python:3.12-slim\nUSER app\n"),
            SimpleNamespace(path="requirements.txt", text="fastapi\npytest\n"),
        ],
    )
    tmap = build_governed_tools(ctx)
    assess = json.loads(tmap["assess_project_architecture"].invoke({}))
    assert "Python" in assess["languages"]
    assert assess["inventory"]["has_docker"] is True

    caps = json.loads(tmap["discover_capabilities"].invoke({"technology": "jenkins"}))
    assert any(c["maturity"] == "T2" for c in caps["capabilities"])

    pipes = json.loads(tmap["synthesize_pipeline_options"].invoke({"require_kubernetes": False, "allow_self_hosted": True}))
    assert pipes["feasible_count"] > 0
    assert "monthly_estimate" in pipes["top_candidates"][0]

    # Local sandbox blocks UNC and sibling paths
    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    sandbox = LocalDirectorySandbox()
    sandbox.enroll_device(ConnectedDevice(device_id="d1", workspace_id="ws-1", hostname="win"))
    grant = sandbox.register_grant(DirectoryGrant(grant_id="g1", workspace_id="ws-1", device_id="d1", canonical_root=str(proj_dir), expires_at=time.time() + 60))
    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path="\\\\server\\share\\secret.txt")
