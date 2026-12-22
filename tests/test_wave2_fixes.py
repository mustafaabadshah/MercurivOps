from __future__ import annotations

import httpx
import pytest

from foundation import env_loader, models
from foundation.agent_runtime.repository_intent import (
    classify_repository_intent,
    enforce_managed_connection_response,
    parse_github_repo_ref,
)


def test_load_local_env_keeps_composio_key_opt_in(tmp_path) -> None:
    (tmp_path / ".env").write_text("COMPOSIO_API_KEY=dummy-not-real\nLLM_BASE_URL=http://localhost:20128/v1\n", encoding="utf-8")
    target: dict[str, str] = {}
    res = env_loader.load_local_env(
        tmp_path,
        env=target,
        allow_in_tests=True,
        require_explicit_managed_mode_for_composio=True,
    )
    assert "LLM_BASE_URL" in target
    assert "COMPOSIO_API_KEY" not in target
    assert "COMPOSIO_API_KEY" in res["skipped_opt_in_keys"]

    target_explicit: dict[str, str] = {"MERCURIVOPS_MANAGED_EXECUTION_MODE": "session"}
    res2 = env_loader.load_local_env(
        tmp_path,
        env=target_explicit,
        allow_in_tests=True,
        require_explicit_managed_mode_for_composio=True,
    )
    assert target_explicit["COMPOSIO_API_KEY"] == "dummy-not-real"
    assert res2["skipped_opt_in_keys"] == []


def test_check_http_status_preserves_structured_metadata() -> None:
    req = httpx.Request("POST", "https://example.com/v1/chat/completions")
    r429 = httpx.Response(429, headers={"retry-after": "12"}, request=req)
    with pytest.raises(models.ProviderError) as exc_429:
        models._check_http_status(r429, "Groq")
    assert exc_429.value.status_code == 429
    assert exc_429.value.retry_after == "12"
    assert exc_429.value.error_code == "rate_limited"

    r401 = httpx.Response(401, request=req)
    with pytest.raises(models.ProviderError) as exc_401:
        models._check_http_status(r401, "Groq")
    assert exc_401.value.status_code == 401
    assert exc_401.value.error_code == "auth_rejected"


def test_parse_github_repo_ref_rejects_reserved_owners() -> None:
    assert parse_github_repo_ref("https://github.com/features/actions") is None
    assert parse_github_repo_ref("https://github.com/login/oauth") is None
    assert parse_github_repo_ref("https://github.com/orgs/acme") is None
    ref = parse_github_repo_ref("https://github.com/mustafaabadshah/MercurivOps")
    assert ref is not None and ref["full_name"] == "mustafaabadshah/MercurivOps"


def test_intent_precedence_with_prior_repo_context() -> None:
    prior = ["Analyze https://github.com/mustafaabadshah/Multi-Agent-AI-Chess-Arena"]
    status_res = classify_repository_intent("is composio connected?", prior_messages=prior)
    assert status_res.intent == "integration_status"
    assert status_res.is_platform_task is True

    edu_res = classify_repository_intent("Explain how GitHub OAuth works.", prior_messages=prior)
    assert edu_res.intent == "general_knowledge"
    assert edu_res.is_platform_task is False


def test_enforce_managed_connection_covers_status_intents() -> None:
    state = {
        "provider": "github",
        "provider_configuration": {"state": "not_configured", "dotenv_key_present_unloaded": True},
        "user_connection": {"state": "not_configured", "active_connection_count": 0},
    }
    bad = "You can create a Personal Access Token (PAT) and export GITHUB_TOKEN."
    for intent in ("integration_connection", "integration_status", "platform_status"):
        fixed = enforce_managed_connection_response(
            bad,
            intent=intent,
            integration_state=state,
            connection_flow_route="/workspaces/ws1/managed-integrations/github/connect-link",
        )
        assert "managed integration flow" in fixed.lower()
