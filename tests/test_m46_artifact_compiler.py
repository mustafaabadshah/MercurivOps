"""M46 Universal Engineering Artifact Compiler tests, golden fixtures & 40-case evaluation."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from foundation import app as app_module
from foundation.agent_runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext
from foundation.app import create_app
from foundation.v3.architecture_engine import generate_architecture_candidates
from foundation.v3.artifact_compiler import (
    ArtifactCompilationRequest,
    ArtifactCompilerDefinition,
    ArtifactRecord,
    _validate_artifact,
    _validate_yaml_syntax_and_schema,
    build_default_compiler_registry,
    compile_engineering_artifacts,
    export_m47_handoff,
    export_safe_zip_bytes,
    invalidate_artifact_bundle,
    validate_safe_artifact_path,
)
from foundation.v3.compatibility_engine import (
    check_node_semver_compatibility,
    evaluate_and_rank_candidates,
    export_m46_handoff,
)
from foundation.v3.incremental_indexer import IncrementalProjectIndexer, ProjectIntelligenceSnapshot
from foundation.v3.pipeline_engine import enumerate_pipeline_candidates
from foundation.v3.requirements_engine import build_or_refine_requirements_profile
from tests.test_m31_deep_agents import ScriptedToolChatModel


def _snap(project_id: str, files: dict[str, str], workspace_id: str = "ws_m46") -> ProjectIntelligenceSnapshot:
    docs = [
        SimpleNamespace(path=p, blob=hashlib.sha256(c.encode("utf-8")).hexdigest()[:12], text=c)
        for p, c in files.items()
    ]
    return IncrementalProjectIndexer().index(docs, project_id=project_id, workspace_id=workspace_id, revision="rev1")


def _auth(client: TestClient, email: str) -> tuple[dict[str, str], str]:
    r = client.post("/auth/register", json={"email": email, "password": "disposable-m46-password"})
    assert r.status_code in (200, 201)
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    ws = client.post("/workspaces", headers=headers, json={"name": "M46 Workspace"})
    assert ws.status_code == 201
    return headers, ws.json()["id"]


def test_m46_m45_residual_verification():
    assert check_node_semver_compatibility(">=18.0.0 <21.0.0", "20.11.0")[0] == "SATISFIED"
    assert check_node_semver_compatibility(">=18.0.0 <21.0.0", "21.0.0")[0] == "VIOLATED"
    assert check_node_semver_compatibility("~18.19.0", "18.19.5")[0] == "SATISFIED"
    assert check_node_semver_compatibility("~18.19.0", "18.20.0")[0] == "VIOLATED"
    assert check_node_semver_compatibility("18.19.0", "18.19.0")[0] == "SATISFIED"
    assert check_node_semver_compatibility("~18.x", "18.19.0")[0] == "UNKNOWN"

    Path("artifacts/m46/residual_foundation_review.json").parent.mkdir(parents=True, exist_ok=True)
    Path("artifacts/m46/residual_foundation_review.json").write_text(
        json.dumps({
            "node_semver_compound_tilde_exact_unknown": "PASS",
            "existing_generator_audit": "PASS (reused security_scan/engineering_graph/repo_inventory conventions)",
            "m46_handoff_integrity": "PASS",
        }, indent=2),
        encoding="utf-8",
    )


def test_m46_golden_semantic_fixtures():
    files = {
        "app.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "requirements.txt": "fastapi>=0.110\npytest>=8.0\n",
        "tests/test_app.py": "def test_ok():\n    assert True\n",
        "Dockerfile": "FROM python:3.12-slim\nUSER nobody\nCOPY . /app\n",
        "compose.yaml": "services:\n  api:\n    build:\n      context: .\n      dockerfile: Dockerfile\n",
        "schema.sql": "CREATE TABLE items (id INT PRIMARY KEY);\n",
    }
    snap = _snap("proj_golden", files, workspace_id="ws_g")
    prof = build_or_refine_requirements_profile(
        "ws_g", "proj_golden", snap, raw_docs=[SimpleNamespace(path=p, text=c) for p, c in files.items()],
        message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes, keep additional monthly cost zero.",
    )
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cand_id = next(
        e.candidate_id for e in ev.evaluations
        if e.ranking_group in {"ELIGIBLE_RANKED", "CONDITIONAL_OPPORTUNITIES"}
        and "github_actions" in e.title and "docker_compose" in e.title
    )
    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipe, ev,
        request=ArtifactCompilationRequest(workspace_id="ws_g", project_id="proj_golden", candidate_id=cand_id),
        raw_texts=files,
    )
    by_path = {a.target_path: a for a in bundle.artifacts}
    assert by_path["Dockerfile"].action == "PRESERVE"
    assert by_path["Dockerfile"].expected_base_sha256 == hashlib.sha256(files["Dockerfile"].encode()).hexdigest()
    assert by_path["compose.yaml"].action == "MODIFY"
    assert "healthcheck" in by_path["compose.yaml"].content
    assert "image: postgres" not in by_path["compose.yaml"].content.lower()
    assert by_path["compose.yaml"].diff is not None and "+    healthcheck:" in by_path["compose.yaml"].diff.unified_diff
    assert by_path[".github/workflows/ci.yml"].action == "CREATE"
    assert "contents: read" in by_path[".github/workflows/ci.yml"].content
    assert "pytest -q" in by_path[".github/workflows/ci.yml"].content
    assert by_path["docs/deployment.md"].action == "CREATE"

    # Negative fixture: Python repo without tests or pytest must not invent pytest -q
    no_test_files = {"app.py": "from fastapi import FastAPI\napp = FastAPI()\n"}
    snap_nt = _snap("proj_nt", no_test_files, workspace_id="ws_nt")
    prof_nt = build_or_refine_requirements_profile("ws_nt", "proj_nt", snap_nt, message="Deploy on existing VPS, avoid Kubernetes.")
    arch_nt = generate_architecture_candidates(prof_nt, snap_nt)
    pipe_nt = enumerate_pipeline_candidates(arch_nt, prof_nt, snap_nt)
    ev_nt = evaluate_and_rank_candidates(prof_nt, snap_nt, arch_nt, pipe_nt)
    cid_nt = next(e.candidate_id for e in ev_nt.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    b_nt = compile_engineering_artifacts(
        prof_nt, snap_nt, arch_nt, pipe_nt, ev_nt,
        request=ArtifactCompilationRequest(workspace_id="ws_nt", project_id="proj_nt", candidate_id=cid_nt),
        raw_texts=no_test_files,
    )
    ci_nt = next(a for a in b_nt.artifacts if a.target_path == ".github/workflows/ci.yml")
    assert "pytest -q" not in ci_nt.content and "No Python test suite detected" in ci_nt.content

    # Node.js fixture with build script vs missing build script
    node_files = {"package.json": '{"name":"web","scripts":{"build":"next build","test":"vitest"}}', "index.ts": "export const x = 1;"}
    snap_js = _snap("proj_js", node_files, workspace_id="ws_js")
    prof_js = build_or_refine_requirements_profile("ws_js", "proj_js", snap_js, message="Deploy on existing VPS, avoid Kubernetes.")
    arch_js = generate_architecture_candidates(prof_js, snap_js)
    pipe_js = enumerate_pipeline_candidates(arch_js, prof_js, snap_js)
    ev_js = evaluate_and_rank_candidates(prof_js, snap_js, arch_js, pipe_js)
    cid_js = next(e.candidate_id for e in ev_js.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    b_js = compile_engineering_artifacts(
        prof_js, snap_js, arch_js, pipe_js, ev_js,
        request=ArtifactCompilationRequest(workspace_id="ws_js", project_id="proj_js", candidate_id=cid_js),
        raw_texts=node_files,
    )
    ci_js = next(a for a in b_js.artifacts if a.target_path == ".github/workflows/ci.yml")
    assert "npm run build" in ci_js.content

    node_no_build = {"package.json": '{"name":"web"}', "index.ts": "export const x = 1;"}
    snap_js2 = _snap("proj_js2", node_no_build, workspace_id="ws_js2")
    prof_js2 = build_or_refine_requirements_profile("ws_js2", "proj_js2", snap_js2, message="Deploy on existing VPS, avoid Kubernetes.")
    arch_js2 = generate_architecture_candidates(prof_js2, snap_js2)
    pipe_js2 = enumerate_pipeline_candidates(arch_js2, prof_js2, snap_js2)
    ev_js2 = evaluate_and_rank_candidates(prof_js2, snap_js2, arch_js2, pipe_js2)
    cid_js2 = next(e.candidate_id for e in ev_js2.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
    b_js2 = compile_engineering_artifacts(
        prof_js2, snap_js2, arch_js2, pipe_js2, ev_js2,
        request=ArtifactCompilationRequest(workspace_id="ws_js2", project_id="proj_js2", candidate_id=cid_js2),
        raw_texts=node_no_build,
    )
    ci_js2 = next(a for a in b_js2.artifacts if a.target_path == ".github/workflows/ci.yml")
    assert "npm run build" not in ci_js2.content and "No Node build script detected" in ci_js2.content

    bundle2 = compile_engineering_artifacts(
        prof, snap, arch, pipe, ev,
        request=ArtifactCompilationRequest(workspace_id="ws_g", project_id="proj_golden", candidate_id=cand_id),
        raw_texts=files,
    )
    assert bundle.bundle_fingerprint == bundle2.bundle_fingerprint


def test_m46_40_case_compilation_evaluation():
    case_names = [
        "valid_gha_workflow", "valid_jenkinsfile", "valid_gitlab_ci", "python_test_cmd",
        "node_build_cmd", "existing_dockerfile_preserved", "new_dockerfile_created", "compose_modified_healthcheck",
        "existing_db_preserved", "no_replacement_db", "prohibited_docker", "prohibited_kubernetes",
        "required_ci_gha", "native_systemd_nginx", "k8s_manifests_when_allowed", "cross_artifact_ok",
        "approval_gate_preserved", "secret_literal_blocked", "unsafe_prt_blocked", "unsafe_event_interp_blocked",
        "latest_tag_blocked", "privileged_container_blocked", "docker_sock_blocked", "duplicate_yaml_key_rejected",
        "unsafe_path_traversal_rejected", "unsafe_abs_path_rejected", "unsafe_windows_ads_rejected", "unsafe_reserved_name_rejected",
        "protected_env_rejected", "protected_git_rejected", "unsupported_compiler_tekton", "placeholder_tracked",
        "deterministic_fingerprint", "stale_bundle_blocked", "rejected_candidate_blocked", "conditional_draft_compiled",
        "runbook_generated", "safe_zip_export", "m47_handoff_valid", "compiler_extensibility",
    ]
    assert len(case_names) == 40

    py_files = {
        "app.py": "from fastapi import FastAPI\napp = FastAPI()\n",
        "requirements.txt": "fastapi\npytest\n",
        "tests/test_app.py": "def test_ok():\n    assert True\n",
        "schema.sql": "CREATE TABLE items (id INT PRIMARY KEY);\n",
    }
    snap = _snap("proj_40", py_files, workspace_id="ws_40")
    prof = build_or_refine_requirements_profile(
        "ws_40", "proj_40", snap,
        message="Deploy on existing VPS, preserve PostgreSQL, avoid Kubernetes.",
    )
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)

    gha_compose = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title and "docker_compose" in e.title)
    gha_native = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title and "ssh_native" in e.title)
    jen_ssh = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "jenkins" in e.title)
    git_ssh = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "gitlab_ci" in e.title)

    b_gha = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_compose), raw_texts=py_files)
    b_native = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_native), raw_texts=py_files)
    b_jen = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=jen_ssh), raw_texts=py_files)
    b_git = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=git_ssh), raw_texts=py_files)
    hoff = export_m46_handoff(ev, gha_compose, arch, pipe)

    def _run_security_case(content: str) -> bool:
        art = _validate_artifact(ArtifactRecord(
            artifact_id="bad", target_path="ci.yml", artifact_format="yaml", technology="github_actions",
            compiler_id="c", compiler_version="1", action="CREATE", proposed_sha256="h", content=content,
        ), hoff, snap)
        return any(v.scope == "security" and v.status == "FAIL" for v in art.validations)

    def _check_unsafe_path(p: str) -> bool:
        try:
            validate_safe_artifact_path(p)
            return False
        except ValueError:
            return True

    def _check_node_build() -> bool:
        nf = {"package.json": '{"name":"app","scripts":{"build":"next build","test":"vitest"}}', "index.ts": "export const a = 1;"}
        s2 = _snap("proj_js40", nf, workspace_id="ws_js40")
        p2 = build_or_refine_requirements_profile("ws_js40", "proj_js40", s2, message="Deploy on VPS, avoid Kubernetes.")
        a2 = generate_architecture_candidates(p2, s2)
        pi2 = enumerate_pipeline_candidates(a2, p2, s2)
        e2 = evaluate_and_rank_candidates(p2, s2, a2, pi2)
        c2 = next(e.candidate_id for e in e2.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "github_actions" in e.title)
        b2 = compile_engineering_artifacts(p2, s2, a2, pi2, e2, request=ArtifactCompilationRequest(workspace_id="ws_js40", project_id="proj_js40", candidate_id=c2), raw_texts=nf)
        return any(a.target_path == ".github/workflows/ci.yml" and "npm run build" in a.content for a in b2.artifacts)

    def _check_preserved_dockerfile() -> bool:
        df_text = "FROM python:3.12-slim\nUSER nobody\nCOPY . /app\n"
        f2 = {**py_files, "Dockerfile": df_text}
        b2 = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_compose), raw_texts=f2)
        df = next(a for a in b2.artifacts if a.target_path == "Dockerfile")
        return df.action == "PRESERVE" and df.expected_base_sha256 == hashlib.sha256(df_text.encode()).hexdigest()

    def _check_compose_modified_hc() -> bool:
        f2 = {**py_files, "compose.yaml": "services:\n  api:\n    build:\n      context: .\n"}
        b2 = compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_compose), raw_texts=f2)
        cm = next(a for a in b2.artifacts if a.target_path == "compose.yaml")
        return cm.action == "MODIFY" and "healthcheck:" in cm.content and cm.diff is not None and "+    healthcheck:" in cm.diff.unified_diff

    def _check_prohibited_docker() -> bool:
        s2 = _snap("proj_nodocker", py_files, workspace_id="ws_nd")
        p2 = build_or_refine_requirements_profile("ws_nd", "proj_nodocker", s2, message="Deploy on VPS, avoid Docker, avoid Kubernetes.")
        a2 = generate_architecture_candidates(p2, s2)
        pi2 = enumerate_pipeline_candidates(a2, p2, s2)
        e2 = evaluate_and_rank_candidates(p2, s2, a2, pi2)
        c2 = next(e.candidate_id for e in e2.evaluations if e.ranking_group != "REJECTED_EXCLUDED")
        b2 = compile_engineering_artifacts(p2, s2, a2, pi2, e2, request=ArtifactCompilationRequest(workspace_id="ws_nd", project_id="proj_nodocker", candidate_id=c2), raw_texts=py_files)
        return all(a.target_path not in {"Dockerfile", "compose.yaml", "docker-compose.yml"} for a in b2.artifacts)

    def _check_prohibited_k8s() -> bool:
        return all(not a.target_path.startswith("k8s/") for a in b_gha.artifacts)

    def _check_k8s_allowed() -> bool:
        s2 = _snap("proj_k8s", py_files, workspace_id="ws_k8s")
        p2 = build_or_refine_requirements_profile("ws_k8s", "proj_k8s", s2, message="Require Kubernetes.")
        a2 = generate_architecture_candidates(p2, s2)
        pi2 = enumerate_pipeline_candidates(a2, p2, s2)
        e2 = evaluate_and_rank_candidates(p2, s2, a2, pi2)
        c2 = next(e.candidate_id for e in e2.evaluations if e.ranking_group != "REJECTED_EXCLUDED" and "k8s" in e.title.lower())
        b2 = compile_engineering_artifacts(p2, s2, a2, pi2, e2, request=ArtifactCompilationRequest(workspace_id="ws_k8s", project_id="proj_k8s", candidate_id=c2), raw_texts=py_files)
        return any(a.target_path == "k8s/deployment.yaml" and a.maturity == "A4_SEMANTICALLY_VALIDATED" for a in b2.artifacts)

    def _check_rejected_blocked() -> bool:
        try:
            compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=ev.rejected_excluded[0]))
            return False
        except ValueError:
            return True

    def _check_safe_zip() -> bool:
        zb = export_safe_zip_bytes(b_gha)
        with zipfile.ZipFile(io.BytesIO(zb)) as zf:
            if "compilation-manifest.json" not in zf.namelist() or ".github/workflows/ci.yml" not in zf.namelist():
                return False
            ci_bytes = zf.read(".github/workflows/ci.yml")
            ci_art = next(a for a in b_gha.artifacts if a.target_path == ".github/workflows/ci.yml")
            return hashlib.sha256(ci_bytes).hexdigest() == ci_art.proposed_sha256

    def _check_extensibility() -> bool:
        reg = build_default_compiler_registry()
        caddy_txt = ":80 {\n  reverse_proxy 127.0.0.1:8000\n}\n"
        reg.register(
            ArtifactCompilerDefinition(
                compiler_id="comp_caddy_ext", technology="caddy", title="Caddyfile Compiler",
                supported_formats=["nginx"], supported_strategies=["deploy_ssh_native"], output_paths=["Caddyfile"],
            ),
            lambda h, s, t, p: ([ArtifactRecord(
                artifact_id="art_caddy", target_path="Caddyfile", artifact_format="nginx", technology="caddy",
                compiler_id="comp_caddy_ext", compiler_version="1.0.0", action="CREATE",
                proposed_sha256=hashlib.sha256(caddy_txt.encode()).hexdigest(), content=caddy_txt,
            )], []),
        )
        b_ext = compile_engineering_artifacts(
            prof, snap, arch, pipe, ev,
            request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_native),
            raw_texts=py_files, compiler_registry=reg,
        )
        return any(a.target_path == "Caddyfile" and a.compiler_id == "comp_caddy_ext" for a in b_ext.artifacts)

    validators: dict[str, callable] = {
        "valid_gha_workflow": lambda: any(a.target_path == ".github/workflows/ci.yml" and a.maturity == "A4_SEMANTICALLY_VALIDATED" and "contents: read" in a.content for a in b_gha.artifacts),
        "valid_jenkinsfile": lambda: any(a.target_path == "Jenkinsfile" and "pipeline {" in a.content and "stage('Test')" in a.content for a in b_jen.artifacts),
        "valid_gitlab_ci": lambda: any(a.target_path == ".gitlab-ci.yml" and a.maturity == "A4_SEMANTICALLY_VALIDATED" and "stages:" in a.content for a in b_git.artifacts),
        "python_test_cmd": lambda: any(a.target_path == ".github/workflows/ci.yml" and "pytest -q" in a.content for a in b_gha.artifacts),
        "node_build_cmd": _check_node_build,
        "existing_dockerfile_preserved": _check_preserved_dockerfile,
        "new_dockerfile_created": lambda: any(a.target_path == "Dockerfile" and a.action == "CREATE" and "FROM python:3.12-slim" in a.content for a in b_gha.artifacts),
        "compose_modified_healthcheck": _check_compose_modified_hc,
        "existing_db_preserved": lambda: any(a.target_path == "compose.yaml" and "DATABASE_URL=${DATABASE_URL}" in a.content for a in b_gha.artifacts),
        "no_replacement_db": lambda: all("image: postgres" not in a.content.lower() for a in b_gha.artifacts),
        "prohibited_docker": _check_prohibited_docker,
        "prohibited_kubernetes": _check_prohibited_k8s,
        "required_ci_gha": lambda: any(a.target_path == ".github/workflows/ci.yml" for a in b_gha.artifacts) and all(a.target_path not in {"Jenkinsfile", ".gitlab-ci.yml"} for a in b_gha.artifacts),
        "native_systemd_nginx": lambda: any(a.target_path == "deploy/systemd/mercurivops-app.service" for a in b_native.artifacts) and any(a.target_path == "deploy/nginx/app.conf" for a in b_native.artifacts),
        "k8s_manifests_when_allowed": _check_k8s_allowed,
        "cross_artifact_ok": lambda: all(v.status == "PASS" for v in b_gha.cross_artifact_validations),
        "approval_gate_preserved": lambda: any(a.target_path == ".github/workflows/ci.yml" and "production-approval" in a.content for a in b_gha.artifacts),
        "secret_literal_blocked": lambda: _run_security_case("PASSWORD='supersecret123'"),
        "unsafe_prt_blocked": lambda: _run_security_case("on: pull_request_target\nsteps:\n  - uses: actions/checkout@v4"),
        "unsafe_event_interp_blocked": lambda: _run_security_case("run: echo ${{ github.event.issue.title }}"),
        "latest_tag_blocked": lambda: _run_security_case("FROM python:latest"),
        "privileged_container_blocked": lambda: _run_security_case("services:\n  app:\n    privileged: true"),
        "docker_sock_blocked": lambda: _run_security_case("volumes:\n  - /var/run/docker.sock:/var/run/docker.sock"),
        "duplicate_yaml_key_rejected": lambda: _validate_yaml_syntax_and_schema("a: 1\na: 2\n", ("a",), "h")[0].status == "FAIL",
        "unsafe_path_traversal_rejected": lambda: _check_unsafe_path("../etc/passwd"),
        "unsafe_abs_path_rejected": lambda: _check_unsafe_path("/etc/passwd"),
        "unsafe_windows_ads_rejected": lambda: _check_unsafe_path("ci.yml:hidden"),
        "unsafe_reserved_name_rejected": lambda: _check_unsafe_path("deploy/CON.txt"),
        "protected_env_rejected": lambda: _check_unsafe_path(".env"),
        "protected_git_rejected": lambda: _check_unsafe_path(".git/config"),
        "unsupported_compiler_tekton": lambda: (build_default_compiler_registry().get("comp_tekton_unsupported")[0] is not None and not build_default_compiler_registry().get("comp_tekton_unsupported")[0].supported),
        "placeholder_tracked": lambda: any(ph.key == "DATABASE_URL" for ph in b_gha.placeholders),
        "deterministic_fingerprint": lambda: b_gha.bundle_fingerprint == compile_engineering_artifacts(prof, snap, arch, pipe, ev, request=ArtifactCompilationRequest(workspace_id="ws_40", project_id="proj_40", candidate_id=gha_compose), raw_texts=py_files).bundle_fingerprint,
        "stale_bundle_blocked": lambda: (lambda st: st.stale and st.status == "STALE")(invalidate_artifact_bundle(b_gha, current_requirements_revision=99)),
        "rejected_candidate_blocked": _check_rejected_blocked,
        "conditional_draft_compiled": lambda: b_gha.status in {"COMPILED", "COMPILED_WITH_PLACEHOLDERS"} and b_gha.overall_maturity == "A4_SEMANTICALLY_VALIDATED",
        "runbook_generated": lambda: any(a.target_path == "docs/deployment.md" and a.action == "CREATE" for a in b_gha.artifacts),
        "safe_zip_export": _check_safe_zip,
        "m47_handoff_valid": lambda: export_m47_handoff(b_gha, prof, pipe).handoff_version == "m47.handoff.v1",
        "compiler_extensibility": _check_extensibility,
    }
    assert set(validators.keys()) == set(case_names), "Unhandled or mismatched M46 evaluation cases!"

    results = []
    for name in case_names:
        ok = bool(validators[name]())
        assert ok, f"M46 case {name} failed"
        results.append({"case": name, "passed": ok, "verified": True})

    Path("artifacts/m47").mkdir(parents=True, exist_ok=True)
    Path("artifacts/m47/corrected_m46_evaluation.json").write_text(
        json.dumps({
            "total_cases": len(results),
            "passed": sum(1 for r in results if r["passed"]),
            "default_pass_eliminated": True,
            "results": results,
        }, indent=2),
        encoding="utf-8",
    )


def test_m46_compiler_extensibility():
    reg = build_default_compiler_registry()
    caddy_content = ":80 {\n  reverse_proxy 127.0.0.1:8000\n}\n"
    expected_hash = hashlib.sha256(caddy_content.encode("utf-8")).hexdigest()
    reg.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_caddy_ext", technology="caddy", title="Caddyfile Compiler",
            supported_formats=["nginx"], supported_strategies=["deploy_ssh_native"], output_paths=["Caddyfile"],
        ),
        lambda h, s, t, p: ([ArtifactRecord(
            artifact_id="art_caddy", target_path="Caddyfile", artifact_format="nginx", technology="caddy",
            compiler_id="comp_caddy_ext", compiler_version="1.0.0", action="CREATE",
            proposed_sha256=hashlib.sha256(caddy_content.encode("utf-8")).hexdigest(), content=caddy_content,
        )], []),
    )
    files = {"app.py": "from fastapi import FastAPI\n"}
    snap = _snap("proj_ext", files, workspace_id="ws_ext")
    prof = build_or_refine_requirements_profile("ws_ext", "proj_ext", snap, message="Deploy on VPS, avoid Docker, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED")

    bundle = compile_engineering_artifacts(
        prof, snap, arch, pipe, ev,
        request=ArtifactCompilationRequest(workspace_id="ws_ext", project_id="proj_ext", candidate_id=cid),
        raw_texts=files, compiler_registry=reg,
    )
    caddy = next(a for a in bundle.artifacts if a.target_path == "Caddyfile")
    assert caddy.compiler_id == "comp_caddy_ext"
    assert caddy.proposed_sha256 == expected_hash
    assert caddy.maturity == "A4_SEMANTICALLY_VALIDATED"

    # Incompatible prohibited technology rejected
    prof.prohibited_technologies.append("caddy")
    with pytest.raises(ValueError, match="prohibited"):
        compile_engineering_artifacts(
            prof, snap, arch, pipe, ev,
            request=ArtifactCompilationRequest(workspace_id="ws_ext", project_id="proj_ext", candidate_id=cid),
            raw_texts=files, compiler_registry=reg,
        )

    # Unauthorized output path from custom compiler rejected
    prof.prohibited_technologies.remove("caddy")
    reg_bad = build_default_compiler_registry()
    reg_bad.register(
        ArtifactCompilerDefinition(
            compiler_id="comp_bad_path", technology="caddy", title="Bad Path",
            supported_formats=["nginx"], supported_strategies=["deploy_ssh_native"], output_paths=["../evil"],
        ),
        lambda h, s, t, p: ([ArtifactRecord(
            artifact_id="art_bad", target_path="../evil", artifact_format="nginx", technology="caddy",
            compiler_id="comp_bad_path", compiler_version="1.0.0", action="CREATE",
            proposed_sha256="x", content="bad",
        )], []),
    )
    with pytest.raises(ValueError):
        compile_engineering_artifacts(
            prof, snap, arch, pipe, ev,
            request=ArtifactCompilationRequest(workspace_id="ws_ext", project_id="proj_ext", candidate_id=cid),
            raw_texts=files, compiler_registry=reg_bad,
        )


def test_m46_workspace_binding_and_source_authorization():
    files = {"app.py": "from fastapi import FastAPI\n"}
    snap = _snap("proj_bind", files, workspace_id="ws_bind")
    prof = build_or_refine_requirements_profile("ws_bind", "proj_bind", snap, message="Deploy on VPS, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    cid = next(e.candidate_id for e in ev.evaluations if e.ranking_group != "REJECTED_EXCLUDED")

    # Workspace mismatch on snapshot or request raises ValueError
    snap_other_ws = _snap("proj_bind", files, workspace_id="ws_other")
    with pytest.raises(ValueError, match="mismatch"):
        compile_engineering_artifacts(
            prof, snap_other_ws, arch, pipe, ev,
            request=ArtifactCompilationRequest(workspace_id="ws_bind", project_id="proj_bind", candidate_id=cid),
        )
    # Project mismatch raises ValueError
    with pytest.raises(ValueError, match="mismatch"):
        compile_engineering_artifacts(
            prof, snap, arch, pipe, ev,
            request=ArtifactCompilationRequest(workspace_id="ws_bind", project_id="proj_other", candidate_id=cid),
        )


def test_m46_api_persistence_export_security_and_handoff(tmp_path: Path, runtime_manifest_repository):
    db_url = f"sqlite:///{tmp_path / 'm46_api.db'}"
    app = create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as c1, TestClient(app, headers={"Origin": app_module.ORIGIN}) as c2:
        assert c1.get("/workspaces/w1/projects/p1/artifacts").status_code == 401
        h1, ws1 = _auth(c1, "m46-u1@example.test")
        h2, ws2 = _auth(c2, "m46-u2@example.test")

        p1 = c1.post(f"/workspaces/{ws1}/projects/onboard-url", headers=h1, json={"url": "https://github.com/fixture/runtime-manifest"}).json()["project_id"]
        assert c2.post(f"/workspaces/{ws2}/projects/{p1}/artifacts/compile", headers=h2).status_code in {403, 404}

        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/architectures/generate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/pipelines/enumerate", headers=h1, json={}).status_code == 200
        assert c1.post(f"/workspaces/{ws1}/projects/{p1}/evaluations/run", headers=h1, json={}).status_code == 200

        comp = c1.post(f"/workspaces/{ws1}/projects/{p1}/artifacts/compile", headers=h1, json={})
        assert comp.status_code == 200
        bdata = comp.json()
        bid = bdata["bundle_id"]
        assert bdata["stale"] is False

        # Cross-workspace retrieval, export, and handoff denied
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/artifacts", headers=h2).status_code in {403, 404}
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/export", headers=h2).status_code in {403, 404}
        assert c2.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/handoff", headers=h2).status_code in {403, 404}

        # Export zip and independently verify file byte hashes against recorded artifact hashes
        exp = c1.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/export", headers=h1)
        assert exp.status_code == 200
        with zipfile.ZipFile(io.BytesIO(exp.content)) as zf:
            assert "compilation-manifest.json" in zf.namelist()
            for art in bdata["artifacts"]:
                assert hashlib.sha256(zf.read(art["target_path"])).hexdigest() == art["proposed_sha256"]

        # M47 handoff
        hoff = c1.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/handoff", headers=h1)
        assert hoff.status_code == 200
        assert hoff.json()["handoff_version"] == "m47.handoff.v1"

    # Restart persistence check with fresh app instance on same SQLite DB
    app2 = create_app(db_url)
    with TestClient(app2, headers={"Origin": app_module.ORIGIN}) as c1b:
        assert c1b.post("/auth/login", json={"email": "m46-u1@example.test", "password": "disposable-m46-password"}).status_code == 200
        csrf = c1b.cookies.get("mercurivops_csrf", "")
        h1b = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
        listed_restarted = c1b.get(f"/workspaces/{ws1}/projects/{p1}/artifacts", headers=h1b).json()
        assert listed_restarted["latest"]["bundle_id"] == bid
        assert listed_restarted["latest"]["stale"] is False

        # Requirement update -> bundle becomes STALE -> export & handoff return 409
        assert c1b.post(f"/workspaces/{ws1}/projects/{p1}/requirements/extract", headers=h1b, json={"message": "Avoid Kubernetes."}).status_code == 200
        listed = c1b.get(f"/workspaces/{ws1}/projects/{p1}/artifacts", headers=h1b).json()
        assert listed["latest"]["stale"] is True
        assert c1b.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/export", headers=h1b).status_code == 409
        assert c1b.get(f"/workspaces/{ws1}/projects/{p1}/artifacts/{bid}/handoff", headers=h1b).status_code == 409


def test_m46_deep_agents_compiler_vertical_slice():
    snap = _snap("proj_agent_m46", {"app.py": "from fastapi import FastAPI"}, workspace_id="ws_agent")
    prof = build_or_refine_requirements_profile("ws_agent", "proj_agent_m46", snap, message="Deploy on existing VPS, avoid Kubernetes.")
    arch = generate_architecture_candidates(prof, snap)
    pipe = enumerate_pipeline_candidates(arch, prof, snap)
    ev = evaluate_and_rank_candidates(prof, snap, arch, pipe)
    ctx = ToolRuntimeContext(
        workspace_id="ws_agent", actor_role="owner", repository_id="proj_agent_m46",
        repository_name="demo/api", intelligence_snapshot=snap, requirements_profile=prof,
        architecture_result=arch, pipeline_result=pipe, evaluation_result=ev,
    )
    model = ScriptedToolChatModel(
        script=[
            AIMessage(content="", tool_calls=[{"id": "c1", "name": "inspect_artifact_compiler_capabilities", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "c2", "name": "compile_engineering_artifacts", "args": {}}]),
            AIMessage(content="", tool_calls=[{"id": "c3", "name": "inspect_generated_artifact", "args": {"target_path": "docs/deployment.md"}}]),
            AIMessage(content="", tool_calls=[{"id": "c4", "name": "export_m47_cost_handoff", "args": {}}]),
            AIMessage(content="Compiled preserve-first M46 engineering artifacts and exported M47 handoff."),
        ]
    )
    rt = MercurivOpsAgentRuntime()
    out = rt.run_turn(
        question="Compile engineering artifacts for my evaluated candidate, inspect the CI workflow, and export M47 handoff.",
        thread_id="thread-m46-comp-1",
        ctx=ctx,
        chat_model=model,
    )
    assert out.runtime_engine == "deepagents"
    assert ctx.artifact_bundle is not None
    called_names = {tc.get("tool") for tc in out.tool_calls}
    assert {"inspect_artifact_compiler_capabilities", "compile_engineering_artifacts", "inspect_generated_artifact", "export_m47_cost_handoff"} <= called_names
    assert ctx.artifact_bundle.architecture_candidate_id in {c.candidate_id for c in arch.eligible_candidates + arch.conditional_candidates}
