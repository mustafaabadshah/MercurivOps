from __future__ import annotations

import sqlalchemy as sa

from foundation import github, models
from foundation.agent_runtime import chat_contract
from foundation.agent_runtime.adaptive_harness import build_system_prompt_for_profile
from foundation.agent_runtime.runtime import SUPERVISOR_SYSTEM_PROMPT
from foundation.store import ensure_schema_columns


def test_credential_regex_word_boundary_no_false_positives() -> None:
    safe_samples = [
        "Receive a task-notification webhook when done.",
        "Install flask-sqlalchemy for ORM support.",
        "Rotate your disk-encryption-key regularly.",
        "Attach the risk-assessment-id to the ticket.",
        "Use Authorization: Bearer [EXAMPLE_ACCESS_TOKEN] and client_secret = '[EXAMPLE_CLIENT_SECRET]'.",
    ]
    for sample in safe_samples:
        assert github.is_safe_model_answer(sample), f"Falsely withheld: {sample}"
        assert chat_contract.safe_text(sample) == sample


def test_credential_regex_still_blocks_real_shaped_secrets() -> None:
    blocked_samples = [
        "key=sk-1234567890abcdef",
        "token=ghp_1234567890abcdefghij",
        "aws=AKIAIOSFODNN7EXAMPLE",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abcdef",
        'password="supersecretvalue123"',
    ]
    for sample in blocked_samples:
        assert not github.is_safe_model_answer(sample), f"Failed to block: {sample}"
        assert chat_contract.safe_text(sample) == "[Sensitive content withheld]"


def test_structured_profile_composes_supervisor_rules() -> None:
    prompt = build_system_prompt_for_profile("STRUCTURED", extra_context=SUPERVISOR_SYSTEM_PROMPT)
    assert "discover_capabilities" in prompt
    assert "repository_intelligence" in prompt
    assert "[EXAMPLE_ACCESS_TOKEN]" in prompt
    assert "PAT (Personal Access Token)" in prompt


def test_omniroute_endpoint_is_lazy(monkeypatch) -> None:
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:29999/v1")
    assert models.available_providers()["omniroute"].endpoint == "http://127.0.0.1:29999/v1/chat/completions"

    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:20128/v1/chat/completions")
    assert models.available_providers()["omniroute"].endpoint == "http://127.0.0.1:20128/v1/chat/completions"


def test_ensure_schema_columns_backfills_mage_operations(tmp_path) -> None:
    db_file = tmp_path / "legacy.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            """
            CREATE TABLE mage_operations (
                id VARCHAR PRIMARY KEY,
                workspace_id VARCHAR NOT NULL,
                project_id VARCHAR NOT NULL,
                pipeline_uuid VARCHAR NOT NULL,
                operation_type VARCHAR NOT NULL,
                state VARCHAR NOT NULL,
                receipt_json VARCHAR NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
    ensure_schema_columns(engine)
    cols = {c["name"] for c in sa.inspect(engine).get_columns("mage_operations")}
    assert {"proposal_id", "credential_ref", "credential_version"} <= cols
    engine.dispose()
