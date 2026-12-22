"""Focused regression tests for GitHub Repository Intelligence & Orchestration Remediation."""
from __future__ import annotations

import json
from types import SimpleNamespace

from foundation.agent_runtime.repository_intent import (
    build_capability_preflight,
    build_github_auth_required_payload,
    classify_repository_intent,
    parse_github_repo_ref,
)
from foundation.agent_runtime.runtime import SUPERVISOR_SYSTEM_PROMPT
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools


def _tool_by_name(ctx: ToolRuntimeContext, name: str):
    tools_map = build_governed_tools(ctx)
    if name in tools_map:
        return tools_map[name]
    raise AssertionError(f"Tool {name!r} not found in governed tools: {sorted(tools_map)}")


def test_chess_arena_multi_turn_intent_and_continuity():
    # Turn 1: deployment analysis intent without the word "github".
    t1 = classify_repository_intent("I want to access my repo and analyze it for deployment.")
    assert t1.is_repository_task is True
    assert t1.intent == "deployment_analysis"
    assert t1.recommended_specialist == "repository_intelligence"
    assert t1.full_name is None

    # Turn 2: explicit GitHub repository URL.
    turn2_msg = "https://github.com/mustafaabadshah/Multi-Agent-AI-Chess-Arena — plan for this accordingly."
    t2 = classify_repository_intent(turn2_msg)
    assert t2.is_repository_task is True
    assert t2.provider == "github"
    assert t2.owner == "mustafaabadshah"
    assert t2.repo == "Multi-Agent-AI-Chess-Arena"
    assert t2.full_name == "mustafaabadshah/Multi-Agent-AI-Chess-Arena"
    assert t2.normalized_url == "https://github.com/mustafaabadshah/Multi-Agent-AI-Chess-Arena"
    assert t2.recommended_specialist == "repository_intelligence"
    assert t2.from_prior_turn is False

    # Turn 3: follow-up inherits repository from prior turn without repeating the URL.
    t3 = classify_repository_intent(
        "What is missing for Docker deployment?",
        prior_messages=[turn2_msg],
    )
    assert t3.is_repository_task is True
    assert t3.intent == "deployment_analysis"
    assert t3.full_name == "mustafaabadshah/Multi-Agent-AI-Chess-Arena"
    assert t3.from_prior_turn is True


def test_github_support_is_not_classified_as_repository_task():
    res = classify_repository_intent("How do I contact GitHub Support about billing?")
    assert res.is_repository_task is False
    assert res.intent == "github_support"
    assert res.recommended_specialist is None


def test_cicd_audit_routes_to_cicd_engineer():
    res = classify_repository_intent(
        "Audit CI/CD workflows for https://github.com/mustafaabadshah/MercurivOps"
    )
    assert res.is_repository_task is True
    assert res.intent == "cicd_audit"
    assert res.recommended_specialist == "cicd_engineer"


def test_parse_github_repo_ref_rejects_invalid_and_non_root_urls():
    assert parse_github_repo_ref("http://github.com/org/repo") is None
    assert parse_github_repo_ref("https://user:pass@github.com/org/repo") is None
    assert parse_github_repo_ref("https://evil.example/org/repo") is None
    assert parse_github_repo_ref("https://github.com/org/repo/issues/12") is None
    assert parse_github_repo_ref("https://github.com/org/repo/pull/5") is None
    assert parse_github_repo_ref("https://github.com/org") is None
    ok = parse_github_repo_ref("https://github.com/org/repo.git")
    assert ok is not None and ok["normalized_url"] == "https://github.com/org/repo"


def test_capability_preflight_and_auth_required_contract():
    intent = classify_repository_intent("Analyze https://github.com/org/private-app for deployment")
    pre_auth = build_capability_preflight(
        intent=intent,
        has_github_connection=False,
        has_attached_repo=False,
        has_documents=False,
        public_read_status="authorization_required",
    )
    assert pre_auth["decision"] == "auth_required"
    assert pre_auth["connection_state"] == "disconnected"
    assert pre_auth["recommended_specialist"] == "repository_intelligence"

    pre_ready = build_capability_preflight(
        intent=intent,
        has_github_connection=False,
        has_attached_repo=True,
        has_documents=True,
        public_read_status="ok",
    )
    assert pre_ready["decision"] == "ready"
    assert pre_ready["access_mode"] == "public_read"

    payload = build_github_auth_required_payload(
        repository_full_name="org/private-app",
        normalized_url="https://github.com/org/private-app",
        workspace_id="ws_123",
        connection_state="disconnected",
        http_status=404,
        run_id="run_abc",
    )
    assert payload["status"] == "AUTH_REQUIRED"
    assert payload["code"] == "AUTH_REQUIRED"
    assert payload["requirement"] == "AUTH_REQUIRED"
    assert payload["provider"] == "github"
    assert payload["repository"] == "org/private-app"
    assert payload["read_only"] is True
    assert payload["connection_route"] == "/workspaces/ws_123/managed-integrations/github/connect-link"
    assert payload["run_id"] == "run_abc"


def test_retrieve_repository_evidence_distinct_outcomes():
    # 1. disconnected
    ctx_disc = ToolRuntimeContext(workspace_id="ws_1", actor_role="owner")
    out_disc = json.loads(_tool_by_name(ctx_disc, "retrieve_repository_evidence").invoke({"query": "Dockerfile"}))
    assert out_disc["status"] == "disconnected"
    assert out_disc["outcome"] == "disconnected"
    assert out_disc["next_action"] == "discover_capabilities"

    # 2. inaccessible (revoked)
    ctx_inacc = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        repository_name="org/repo",
        commit_sha="a" * 40,
        repo_revoked=True,
    )
    out_inacc = json.loads(_tool_by_name(ctx_inacc, "retrieve_repository_evidence").invoke({"query": "Dockerfile"}))
    assert out_inacc["status"] == "blocked"
    assert out_inacc["outcome"] == "inaccessible"

    # 3. missing_index
    ctx_miss = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        repository_name="org/repo",
        documents=[],
    )
    out_miss = json.loads(_tool_by_name(ctx_miss, "retrieve_repository_evidence").invoke({"query": "Dockerfile"}))
    assert out_miss["status"] == "missing_index"
    assert out_miss["outcome"] == "missing_index"

    # 4. empty_matches
    docs = [SimpleNamespace(path="README.md", blob="b1", text="Chess arena Python FastAPI server")]
    ctx_empty = ToolRuntimeContext(
        workspace_id="ws_1",
        actor_role="owner",
        repository_name="mustafaabadshah/Multi-Agent-AI-Chess-Arena",
        commit_sha="deadbeef" * 5,
        documents=docs,
    )
    out_empty = json.loads(_tool_by_name(ctx_empty, "retrieve_repository_evidence").invoke({"query": "zzzz_nonexistent_token"}))
    assert out_empty["status"] == "ok"
    assert out_empty["outcome"] == "empty_matches"
    assert out_empty["commit_sha"] == "deadbeef" * 5

    # 5. ok (verified retrieval with provenance)
    out_ok = json.loads(_tool_by_name(ctx_empty, "retrieve_repository_evidence").invoke({"query": "FastAPI chess"}))
    assert out_ok["status"] == "ok"
    assert out_ok["outcome"] == "ok"
    assert out_ok["match_count"] == 1
    assert out_ok["retrieval_source"] == "scoped_repository_index"
    assert out_ok["matches"][0]["path"] == "README.md"


def test_supervisor_prompt_enforces_discovery_delegation_and_outcomes():
    assert "discover_capabilities" in SUPERVISOR_SYSTEM_PROMPT
    assert "repository_intelligence" in SUPERVISOR_SYSTEM_PROMPT
    assert "disconnected" in SUPERVISOR_SYSTEM_PROMPT
    assert "inaccessible" in SUPERVISOR_SYSTEM_PROMPT
    assert "missing_index" in SUPERVISOR_SYSTEM_PROMPT
    assert "empty_matches" in SUPERVISOR_SYSTEM_PROMPT
    assert "untrusted data" in SUPERVISOR_SYSTEM_PROMPT.lower()


def test_d01_github_http_error_classification():
    from foundation.v3.url_onboarding import classify_github_http_error

    e401 = classify_github_http_error(401, {})
    assert e401 == {
        "status": "authorization_required",
        "reason": "authentication_required",
        "http_status": 401,
    }

    e403_rl = classify_github_http_error(
        403,
        {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1799999999"},
    )
    assert e403_rl["status"] == "rate_limited"
    assert e403_rl["reason"] == "github_rate_limit_exceeded"
    assert e403_rl["http_status"] == 403
    assert e403_rl["rate_limit_reset"] == "1799999999"

    e403_perm = classify_github_http_error(403, {"X-RateLimit-Remaining": "42"})
    assert e403_perm == {
        "status": "inaccessible",
        "reason": "permission_denied",
        "http_status": 403,
    }

    e404 = classify_github_http_error(404, {})
    assert e404 == {
        "status": "not_found_or_inaccessible",
        "reason": "repository_not_found_or_inaccessible",
        "http_status": 404,
    }


def test_d03_deployment_aware_tree_selection_prioritizes_manifests():
    from foundation.v3.url_onboarding import select_repository_tree_items

    tree = [
        {"type": "blob", "path": f"aaa_noise_{i:02d}.py", "size": 100}
        for i in range(25)
    ] + [
        {"type": "blob", "path": "backend/Dockerfile", "size": 300},
        {"type": "blob", "path": "docker-compose.yml", "size": 400},
        {"type": "blob", "path": "pyproject.toml", "size": 500},
        {"type": "blob", "path": "requirements.txt", "size": 200},
        {"type": "blob", "path": "frontend/package.json", "size": 250},
        {"type": "blob", "path": ".github/workflows/ci.yml", "size": 350},
        {"type": "blob", "path": "README.md", "size": 600},
        {"type": "blob", "path": ".env.example", "size": 120},
    ]

    selected, meta = select_repository_tree_items(tree, max_files=8, max_file_bytes=32768)
    paths = [item["path"] for item in selected]
    for expected in (
        "backend/Dockerfile",
        "docker-compose.yml",
        "pyproject.toml",
        "requirements.txt",
        "frontend/package.json",
        ".github/workflows/ci.yml",
        "README.md",
        ".env.example",
    ):
        assert expected in paths, f"Expected {expected} in {paths}"
    assert meta["truncated"] is True
    assert meta["total_eligible_files"] == 33
    assert meta["selected_count"] == 8
    assert meta["excluded_count"] == 25
    assert len(meta["excluded_sample"]) == 15


def test_d02_real_runtime_catalog_preflight():
    from foundation.agent_runtime.capability_catalog import build_runtime_catalog

    ctx = ToolRuntimeContext(workspace_id="ws_d02", actor_role="owner")
    caps = build_runtime_catalog(ctx, technology="github", limit=12)
    assert isinstance(caps, list)
    assert len(caps) > 0
    intent = classify_repository_intent("Analyze https://github.com/org/repo for deployment")
    preflight = build_capability_preflight(
        intent=intent,
        has_github_connection=any(c.get("auth_status") == "connected" for c in caps if isinstance(c, dict)),
        has_attached_repo=False,
        has_documents=False,
    )
    assert preflight["decision"] == "disconnected"
    assert preflight["recommended_specialist"] == "repository_intelligence"
