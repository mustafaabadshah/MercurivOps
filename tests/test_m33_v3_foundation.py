from __future__ import annotations

import os
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.v3 import (
    ConnectedDevice,
    DirectoryGrant,
    LocalDirectorySandbox,
    LocalGrantError,
    PipelineSynthesizer,
    ProjectConstraints,
    build_default_capability_registry,
    build_seed_knowledge_store,
    classify_repository_artifacts,
    onboard_repository_from_url,
    parse_repository_url,
    project_context_from_repository,
)
from foundation.v3.capability_registry import CapabilityManifest
from foundation.v3.tech_knowledge import TechnologyRecord


def test_project_context_backward_compatible_mapping():
    repo = SimpleNamespace(id="r1", name="org/demo", commit="abc123", installation_id=42)
    docs = [SimpleNamespace(path="Dockerfile", blob="b1", text="FROM python:3.12-slim")]
    ctx = project_context_from_repository("ws-1", repo, docs)
    assert ctx.workspace_id == "ws-1"
    assert ctx.sources[0].source_type == "git_repository"
    assert ctx.sources[0].revision.commit_sha == "abc123"
    assert ctx.evidence[0].path == "Dockerfile"


def test_url_onboarding_ssrf_and_provider_detection(monkeypatch):
    with pytest.raises(ValueError):
        parse_repository_url("http://github.com/org/repo")
    with pytest.raises(ValueError):
        parse_repository_url("https://user:pass@github.com/org/repo")
    with pytest.raises(ValueError):
        parse_repository_url("https://127.0.0.1/org/repo")

    gl_ctx, gl_docs, gl_info = onboard_repository_from_url("https://gitlab.com/org/demo", workspace_id="ws-1")
    assert gl_info["status"] == "connector_required"
    assert gl_docs == []
    assert gl_ctx.sources[0].maturity == "T1"


def test_local_directory_sandbox_containment_and_adversarial_blocks(tmp_path):
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_secret = outside_dir / "secret.txt"
    outside_secret.write_text("top-secret", encoding="utf-8")

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "README.md").write_text("# Demo", encoding="utf-8")
    (project_dir / ".env").write_text("SECRET=123", encoding="utf-8")
    (project_dir / "cert.pem").write_text("PEM", encoding="utf-8")

    symlink_path = project_dir / "escape.txt"
    try:
        os.symlink(outside_secret, symlink_path)
        symlink_created = True
    except OSError:
        symlink_created = False

    sandbox = LocalDirectorySandbox()
    sandbox.enroll_device(ConnectedDevice(device_id="dev-1", workspace_id="ws-1", hostname="win-dev"))
    grant = sandbox.register_grant(
        DirectoryGrant(
            grant_id="grant-1",
            workspace_id="ws-1",
            device_id="dev-1",
            canonical_root=str(project_dir),
            expires_at=time.time() + 300,
        )
    )

    files = sandbox.list_files(grant_id=grant.grant_id, workspace_id="ws-1")
    assert files == ["README.md"]  # .env and cert.pem excluded

    read_res = sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path="README.md")
    assert "# Demo" in read_res["content"]

    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path="../outside/secret.txt")
    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path=str(outside_secret))
    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path=".env")
    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-2", relative_path="README.md")
    with pytest.raises(LocalGrantError):
        sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path="README.md", kill_switch_state="emergency_halt")

    if symlink_created:
        with pytest.raises(LocalGrantError):
            sandbox.read_file(grant_id=grant.grant_id, workspace_id="ws-1", relative_path="escape.txt")

    sandbox.revoke_grant(grant.grant_id, "ws-1")
    with pytest.raises(LocalGrantError):
        sandbox.list_files(grant_id=grant.grant_id, workspace_id="ws-1")


def test_repo_inventory_preserve_first_classification():
    valid_docs = [
        SimpleNamespace(path="Dockerfile", text="FROM python:3.12-slim\nUSER app\n"),
        SimpleNamespace(path=".github/workflows/ci.yml", text="on: [push]\npermissions:\n  contents: read\njobs:\n  test:\n    runs-on: ubuntu-latest\n"),
    ]
    inv = classify_repository_artifacts(valid_docs)
    assert inv["has_ci"] and inv["has_docker"] and not inv["has_k8s"]
    by_type = {a["artifact_type"]: a for a in inv["artifacts"]}
    assert by_type["dockerfile"]["classification"] == "PRESENT_VALID"
    assert by_type["github_actions"]["classification"] == "PRESENT_VALID"

    no_container_inv = classify_repository_artifacts([SimpleNamespace(path="main.py", text="print('hi')")])
    by_type2 = {a["artifact_type"]: a for a in no_container_inv["artifacts"]}
    assert by_type2["ci_pipeline"]["classification"] == "MISSING_REQUIRED"
    assert by_type2["kubernetes"]["classification"] == "NOT_APPLICABLE"


def test_capability_registry_and_tech_knowledge_freshness():
    reg = build_default_capability_registry()
    assert reg.get("jenkins.pipeline.generate").maturity == "T2"
    assert reg.get("mercurivops.repository.read").maturity == "T5"
    reg.register(CapabilityManifest(capability_id="ansible.playbook.lint", technology="ansible", mechanism="cli", maturity="T2"))
    assert reg.get("ansible.playbook.lint") is not None

    now_ts = 1_700_000_000.0
    store = build_seed_knowledge_store(now_ts=now_ts)
    assert store.lookup("opentofu", now_ts=now_ts)["status"] == "verified"
    assert store.lookup("opentofu", now_ts=now_ts + 86400 * 30)["status"] == "expired"
    assert store.lookup("nonexistent_tool", now_ts=now_ts)["status"] == "unknown"

    store.add_record(
        TechnologyRecord(
            technology="opentofu",
            category="iac",
            observed_version="1.8.0",
            source_url="https://opentofu.org/docs/",
            source_type="official",
            retrieved_at=now_ts,
            last_verified_at=now_ts,
            content_hash="h1",
        )
    )
    store.add_record(
        TechnologyRecord(
            technology="opentofu",
            category="iac",
            observed_version="1.9.0",
            source_url="https://github.com/opentofu/opentofu/releases",
            source_type="github_release",
            retrieved_at=now_ts,
            last_verified_at=now_ts,
            content_hash="h2",
        )
    )
    assert store.lookup("opentofu", now_ts=now_ts)["status"] == "conflict"


def test_pipeline_synthesizer_constraints_and_deduplication():
    synth = PipelineSynthesizer()
    default_res = synth.synthesize()
    assert default_res.raw_combinations == 81
    assert default_res.feasible_count > 0
    assert default_res.rejected_count > 0
    ids = [c.candidate_id for c in default_res.candidates]
    assert len(ids) == len(set(ids))

    k8s_only = synth.synthesize(constraints=ProjectConstraints(require_kubernetes=True, allow_self_hosted=False))
    assert all(c.runtime == "kubernetes" and c.ci != "jenkins" for c in k8s_only.candidates)


def test_api_v3_onboard_synthesize_and_capabilities(tmp_path, monkeypatch):
    def fake_get(self, url, **_kw):
        if url.endswith("/repos/org/sample"):
            return httpx.Response(200, json={"default_branch": "main", "private": False}, request=httpx.Request("GET", url))
        if url.endswith("/branches/main"):
            return httpx.Response(200, json={"commit": {"sha": "abc123def"}}, request=httpx.Request("GET", url))
        if "/git/trees/" in url:
            return httpx.Response(
                200,
                json={"tree": [{"type": "blob", "path": "Dockerfile", "size": 30, "sha": "b1"}]},
                request=httpx.Request("GET", url),
            )
        if "raw.githubusercontent.com" in url:
            return httpx.Response(200, text="FROM python:3.12-slim\nUSER app\n", request=httpx.Request("GET", url))
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.Client, "get", fake_get)

    db_url = f"sqlite:///{tmp_path / 'v3_api.sqlite3'}"
    api = app_module.create_app(db_url)
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "v3@example.com", "password": "correct-horse-battery-staple", "name": "V3 Owner"},
        )
        assert reg.status_code in (200, 201)
        ws_id = client.post("/workspaces", json={"name": "V3 Lab"}).json()["id"]

        onb = client.post(f"/workspaces/{ws_id}/projects/onboard-url", json={"url": "https://github.com/org/sample"})
        assert onb.status_code == 200
        body = onb.json()
        assert body["status"] == "onboarded"
        assert body["inventory"]["has_docker"] is True
        assert len(body["recommended_pipelines"]) >= 1

        caps = client.get(f"/workspaces/{ws_id}/capabilities").json()["capabilities"]
        assert any(c["capability_id"] == "jenkins.pipeline.generate" and c["maturity"] == "T2" for c in caps)

        knw = client.get(f"/workspaces/{ws_id}/knowledge/kubernetes").json()
        assert knw["status"] == "verified"

        syn = client.post(f"/workspaces/{ws_id}/pipelines/synthesize", json={"require_kubernetes": True}).json()
        assert all(c["runtime"] == "kubernetes" for c in syn["candidates"])
