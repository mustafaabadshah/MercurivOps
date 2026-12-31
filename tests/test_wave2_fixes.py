from __future__ import annotations

import httpx
import pytest

from foundation import models
from foundation.agent_runtime.repository_intent import (
    classify_repository_intent,
    enforce_managed_connection_response,
    parse_github_repo_ref,
)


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
    status_res = classify_repository_intent("is github connected?", prior_messages=prior)
    assert status_res.intent == "integration_status"
    assert status_res.is_platform_task is True

    edu_res = classify_repository_intent("Explain how GitHub OAuth works.", prior_messages=prior)
    assert edu_res.intent == "general_knowledge"
    assert edu_res.is_platform_task is False


def test_enforce_managed_connection_covers_status_intents() -> None:
    state = {
        "provider": "github",
        "provider_configuration": {"state": "not_configured"},
        "user_connection": {"state": "not_configured", "active_connection_count": 0},
    }
    bad = "You can create a Personal Access Token (PAT) and export GITHUB_TOKEN."
    for intent in ("integration_connection", "integration_status", "platform_status"):
        fixed = enforce_managed_connection_response(
            bad,
            intent=intent,
            integration_state=state,
            connection_flow_route="Use the 'Connectors' page.",
        )
        assert "Personal Access Token" not in fixed
        assert "Use the 'Connectors' page." in fixed
