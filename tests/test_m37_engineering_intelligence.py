from __future__ import annotations

import hashlib
import json
import os
import socket
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from foundation.v3 import (
    IncrementalProjectIndexer,
    PipelineSynthesizer,
    ProjectConstraints,
    analyze_change_impact,
    build_engineering_graph,
    hybrid_search,
    query_engineering_graph,
)
from foundation.v3.execution_workspace import ExecutionWorkspaceManager, PatchOperation
from services.local_agent.terminal_exec import APPROVED_ENV_VARS, _scrubbed_subprocess_env


def _doc(path: str, text: str) -> SimpleNamespace:
    return SimpleNamespace(
        path=path,
        blob=hashlib.sha256(text.encode("utf-8")).hexdigest()[:12],
        text=text,
    )


def test_m37_positive_env_allowlist_scrubs_secrets(monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk_secret_123")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws_secret_456")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_secret_789")
    monkeypatch.setenv("DATABASE_URL", "postgres://user:pass@localhost/db")
    monkeypatch.setenv("CUSTOM_UNAPPROVED_VAR", "should_not_leak")

    env = _scrubbed_subprocess_env()
    assert set(k.upper() for k in env).issubset(APPROVED_ENV_VARS)
    assert "GROQ_API_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert "DATABASE_URL" not in env
    assert "CUSTOM_UNAPPROVED_VAR" not in env
    if "PATH" in os.environ:
        assert "PATH" in env


def test_m37_crash_window_reconciliation(tmp_path: Path) -> None:
    src = tmp_path / "repo"
    src.mkdir()
    (src / "app.py").write_text("print('v1')\n", encoding="utf-8")

    mgr = ExecutionWorkspaceManager(base_dir=tmp_path / "exec_root")
    ws = mgr.create_workspace(str(src), prefer_worktree=False)

    res = mgr.apply_patch(
        ws.exec_workspace_id,
        [PatchOperation(path="app.py", operation="modify", content="print('v2')\n")],
    )
    expected_sha = res["changed_files"][0]["sha256"]

    ok = mgr.reconcile_patch_intent(ws.exec_workspace_id, {"app.py": expected_sha})
    assert ok["status"] == "SUCCEEDED"
    assert ok["mismatches"] == []

    # Simulate partial/stale write on disk after crash
    (Path(ws.workspace_root) / "app.py").write_text("print('corrupt')\n", encoding="utf-8")
    partial = mgr.reconcile_patch_intent(ws.exec_workspace_id, {"app.py": expected_sha})
    assert partial["status"] == "RECONCILIATION_REQUIRED"
    assert "app.py" in partial["mismatches"]

    missing = mgr.reconcile_patch_intent(ws.exec_workspace_id, {"missing.py": "deadbeef"})
    assert missing["status"] == "RECONCILIATION_REQUIRED"
    assert "missing.py" in missing["mismatches"]

    mgr.cleanup_workspace(ws.exec_workspace_id)


def test_m37_incremental_indexer_and_parsers() -> None:
    docs_v1 = [
        _doc(
            "app/main.py",
            "from fastapi import FastAPI\nimport redis\n\napp = FastAPI()\n\n@app.get('/health')\ndef health_check():\n    return {'ok': True}\n",
        ),
        _doc(
            "Dockerfile",
            "FROM python:3.12-slim\nEXPOSE 8000\nCMD [\"uvicorn\", \"app.main:app\"]\n",
        ),
        _doc(
            "docker-compose.yml",
            "services:\n  api:\n    build: .\n    ports:\n      - \"8000:8000\"\n  postgres:\n    image: postgres:16\n",
        ),
        _doc(
            ".github/workflows/ci.yml",
            "on: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.12'\n      - run: pytest -q\n",
        ),
        _doc(
            "infra/main.tf",
            'resource "aws_ecs_service" "api" {\n  name = "api"\n}\n',
        ),
        _doc(
            "k8s/deployment.yaml",
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\n",
        ),
    ]

    indexer = IncrementalProjectIndexer()
    snap1 = indexer.index(docs_v1, project_id="proj_1", workspace_id="ws_1", revision="rev1")
    for k, v in {
        "total_files": 6,
        "added": 6,
        "modified": 0,
        "removed": 0,
        "unchanged": 0,
        "reparsed": 6,
        "reused": 0,
    }.items():
        assert snap1.stats[k] == v
    assert "health_check" in [s.name for s in snap1.files["app/main.py"].symbols]
    assert 8000 in snap1.files["Dockerfile"].ports
    assert "api" in snap1.files["docker-compose.yml"].metadata["services"]
    assert "aws_ecs_service.api" in snap1.files["infra/main.tf"].metadata["resources"]
    assert snap1.files["k8s/deployment.yaml"].kind == "kubernetes"

    # Second pass: 1 modified, 1 removed, 1 added, 4 unchanged
    docs_v2 = [
        docs_v1[0],
        docs_v1[1],
        docs_v1[2],
        docs_v1[3],
        _doc("infra/main.tf", 'resource "aws_ecs_service" "api_v2" {\n  name = "api-v2"\n}\n'),
        _doc("tests/test_api.py", "def test_health():\n    assert True\n"),
    ]
    snap2 = indexer.index(
        docs_v2,
        project_id="proj_1",
        workspace_id="ws_1",
        revision="rev2",
        prior_snapshot=snap1,
    )
    for k, v in {
        "total_files": 6,
        "added": 1,
        "modified": 1,
        "removed": 1,
        "unchanged": 4,
        "reparsed": 2,
        "reused": 4,
    }.items():
        assert snap2.stats[k] == v
    assert snap2.files["app/main.py"] is snap1.files["app/main.py"]


def test_m37_graph_consistency_impact_and_hybrid_search() -> None:
    docs = [
        _doc(
            "backend/app.py",
            "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/items')\ndef list_items():\n    return []\n",
        ),
        _doc(
            "package.json",
            json.dumps({"name": "web", "scripts": {"build": "next build"}, "dependencies": {"next": "15.0.0"}}),
        ),
        _doc(
            "Dockerfile",
            "FROM python:3.11-slim\nEXPOSE 8000\n",
        ),
        _doc(
            "docker-compose.yml",
            "services:\n  api:\n    build:\n      dockerfile: Dockerfile.missing\n    ports:\n      - \"9000:9000\"\n",
        ),
        _doc(
            ".github/workflows/ci.yml",
            "jobs:\n  ci:\n    steps:\n      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.12'\n      - run: npm test\n",
        ),
    ]
    snap = IncrementalProjectIndexer().index(docs, project_id="proj_graph", workspace_id="ws_1", revision="abc123")
    build_engineering_graph(snap)

    categories = {f["category"] for f in snap.consistency_findings}
    assert "compose_missing_dockerfile" in categories
    assert "port_mismatch" in categories
    assert "python_version_mismatch" in categories
    assert "missing_npm_script" in categories

    edges = query_engineering_graph(snap, relation="EXPOSES_PORT")
    assert any(e["target"] == "port:8000" for e in edges)

    impact = analyze_change_impact(snap, target_port=8000)
    assert "Dockerfile" in impact["affected_files"]
    assert impact["revision"] == "abc123"

    results = hybrid_search(snap, "list_items fastapi", limit=3)
    assert results
    assert results[0]["path"] == "backend/app.py"
    assert results[0]["revision"] == "abc123"


def test_m37_deep_agent_tools_and_pipeline_synthesis() -> None:
    docs = [
        _doc("app.py", "from fastapi import FastAPI\napp = FastAPI()\n"),
        _doc("Dockerfile", "FROM python:3.12-slim\nEXPOSE 8000\n"),
        _doc(".gitlab-ci.yml", "stages:\n  - test\n  - deploy\n"),
    ]
    ctx = ToolRuntimeContext(
        workspace_id="ws_m37",
        repository_id="owner/repo",
        commit_sha="sha_m37",
        documents=docs,
    )
    tools = build_governed_tools(ctx)
    assert "query_project_graph" in tools
    assert "analyze_project_change_impact" in tools
    assert "search_project_intelligence" in tools

    graph_out = json.loads(tools["query_project_graph"].invoke({"relation": "EXPOSES_PORT"}))
    assert graph_out["nodes_count"] >= 2
    assert any(e["target"] == "port:8000" for e in graph_out["edges"])

    impact_out = json.loads(tools["analyze_project_change_impact"].invoke({"target_port": 8000}))
    assert "Dockerfile" in impact_out["affected_files"]

    search_out = json.loads(tools["search_project_intelligence"].invoke({"query": "fastapi app"}))
    assert search_out["matches"][0]["path"] == "app.py"

    # Repo-informed PipelineSynthesizer preserves existing CI
    synth = PipelineSynthesizer().synthesize(
        constraints=ProjectConstraints(prefer_managed=True),
        has_docker=True,
        existing_ci_engines={"gitlab_ci"},
    )
    assert synth.candidates[0].ci == "gitlab_ci"


def test_m37_api_project_intelligence_endpoint(tmp_path: Path, monkeypatch) -> None:
    client_type = httpx.Client
    resolve = socket.getaddrinfo
    sha = "a" * 40

    def fixture_dns(host, port, *args, **kwargs):
        if host == "github.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]
        return resolve(host, port, *args, **kwargs)

    def fixture(request):
        if request.url.path == "/repos/org/sample":
            return httpx.Response(200, json={"default_branch": "main"})
        if request.url.path == "/repos/org/sample/branches/main":
            return httpx.Response(200, json={"commit": {"sha": sha}})
        if request.url.path == f"/repos/org/sample/git/trees/{sha}":
            return httpx.Response(200, json={"tree": [{"path": "app.py", "type": "blob", "size": 20, "sha": "b" * 40}]})
        if request.url.host == "raw.githubusercontent.com" and request.url.path == f"/org/sample/{sha}/app.py":
            return httpx.Response(200, text="from fastapi import FastAPI")
        raise AssertionError(f"Unexpected fixture request: {request.url}")

    monkeypatch.setattr(httpx, "Client", lambda **options: client_type(transport=httpx.MockTransport(fixture), **options))
    monkeypatch.setattr(socket, "getaddrinfo", fixture_dns)
    api = app_module.create_app(f"sqlite:///{tmp_path / 'm37.sqlite3'}")
    with TestClient(api, headers={"Origin": app_module.ORIGIN}) as client:
        reg = client.post(
            "/auth/register",
            json={"email": "m37@example.com", "password": "StrongPassword123!", "name": "M37 Tester"},
        )
        assert reg.status_code in (200, 201)
        ws_id = client.post("/workspaces", json={"name": "M37 Lab"}).json()["id"]

        onb = client.post(f"/workspaces/{ws_id}/projects/onboard-url", json={"url": "https://github.com/org/sample"})
        assert onb.status_code == 200
        proj_id = onb.json()["project_id"]

        resp = client.get(f"/workspaces/{ws_id}/projects/{proj_id}/intelligence")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["project_id"] == proj_id
        assert "graph_nodes" in payload
        assert "graph_edges" in payload
        assert "consistency_findings" in payload


def test_m37_12_fixture_intelligence_evaluation() -> None:
    fixtures = [
        ("fastapi_postgres", [_doc("api/main.py", "from fastapi import FastAPI\nimport sqlalchemy\n"), _doc("Dockerfile", "FROM python:3.12\nEXPOSE 8000\n")], "fastapi", []),
        ("nextjs_web", [_doc("package.json", '{"dependencies":{"next":"15.0.0"}}'), _doc("src/app/page.tsx", "export default function Page() { return null; }")], "next", []),
        ("port_mismatch", [_doc("Dockerfile", "FROM python:3.12\nEXPOSE 8000\n"), _doc("docker-compose.yml", "services:\n  api:\n    ports:\n      - '9000:9000'\n")], "compose", ["port_mismatch"]),
        ("missing_dockerfile", [_doc("docker-compose.yml", "services:\n  api:\n    build:\n      dockerfile: Dockerfile.prod\n")], "dockerfile", ["compose_missing_dockerfile"]),
        ("missing_npm_test", [_doc("package.json", '{"scripts":{"build":"vite build"}}'), _doc(".github/workflows/ci.yml", "steps:\n  - run: npm test\n")], "npm", ["missing_npm_script"]),
        ("py_version_drift", [_doc("Dockerfile", "FROM python:3.10\n"), _doc(".github/workflows/ci.yml", "with:\n  python-version: '3.12'\n")], "python", ["python_version_mismatch"]),
        ("terraform_ecs", [_doc("infra/ecs.tf", 'resource "aws_ecs_cluster" "main" {}\n')], "aws_ecs_cluster", []),
        ("k8s_deploy", [_doc("k8s/api.yaml", "apiVersion: apps/v1\nkind: Deployment\n")], "deployment", []),
        ("redis_worker", [_doc("worker/tasks.py", "import redis\ndef run_job():\n    pass\n")], "run_job", []),
        ("gitlab_ci_repo", [_doc(".gitlab-ci.yml", "stages:\n  - test\n"), _doc("app.py", "def main():\n    pass\n")], "gitlab", []),
        ("ci_missing_df", [_doc(".github/workflows/build.yml", "steps:\n  - run: docker build -f Dockerfile.api .\n")], "docker", ["ci_missing_dockerfile"]),
        ("pytest_suite", [_doc("tests/test_core.py", "def test_smoke():\n    assert 1 == 1\n"), _doc("core.py", "def core_fn():\n    return 1\n")], "core_fn", []),
    ]

    results = []
    passed = 0
    for name, docs, query, expected_cats in fixtures:
        snap = IncrementalProjectIndexer().index(docs, project_id=name, workspace_id="eval", revision="eval1")
        build_engineering_graph(snap)
        hits = hybrid_search(snap, query, limit=3)
        found_cats = [f["category"] for f in snap.consistency_findings]
        cat_ok = all(c in found_cats for c in expected_cats)
        hit_ok = len(hits) > 0
        ok = cat_ok and hit_ok
        if ok:
            passed += 1
        results.append({
            "fixture": name,
            "files": len(snap.files),
            "nodes": len(snap.graph_nodes),
            "edges": len(snap.graph_edges),
            "findings": found_cats,
            "top_hit": hits[0]["path"] if hits else None,
            "passed": ok,
        })

    out_dir = Path("artifacts/m37")
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "retrieval_evaluation.json").write_text(
        json.dumps({"total_fixtures": len(fixtures), "passed": passed, "results": results}, indent=2),
        encoding="utf-8",
    )
    assert passed == len(fixtures)
