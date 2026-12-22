"""Focused offline regression tests for Platform Intent & Integration Awareness Remediation (WP-A..WP-F)."""
from __future__ import annotations

from foundation.agent_runtime.repository_intent import (
    classify_repository_intent,
    resolve_integration_state,
)
from foundation.agent_runtime.runtime import SUPERVISOR_SYSTEM_PROMPT
from foundation.env_loader import dotenv_key_presence, load_local_env


def test_platform_and_integration_intent_classification():
    # Misspelled GitHub sign-in / connection question.
    c1 = classify_repository_intent("can i connct githb as signin")
    assert c1.is_platform_task is True
    assert c1.should_run_preflight is True
    assert c1.intent == "integration_connection"
    assert c1.target_provider == "github"

    # Misspelled Composio status question.
    c2 = classify_repository_intent("is composio conncected?")
    assert c2.is_platform_task is True
    assert c2.should_run_preflight is True
    assert c2.intent == "integration_status"
    assert c2.target_provider == "composio"

    # GitHub connection / disconnection requests.
    c3 = classify_repository_intent("Connect my GitHub.")
    assert c3.intent == "integration_connection" and c3.target_provider == "github"
    c4 = classify_repository_intent("Disconnect GitHub.")
    assert c4.intent == "integration_connection" and c4.target_provider == "github"

    # Connected integrations & discovery.
    c5 = classify_repository_intent("Show my connected integrations.")
    assert c5.intent == "integration_status" and c5.should_run_preflight is True
    c6 = classify_repository_intent("What integrations are available?")
    assert c6.intent == "integration_discovery" and c6.should_run_preflight is True

    # Platform status / why can't you access.
    c7 = classify_repository_intent("Why can't you access my repository?")
    assert c7.intent == "platform_status" and c7.should_run_preflight is True
    c8 = classify_repository_intent("Which tools can you access?")
    assert c8.intent == "platform_status" and c8.should_run_preflight is True

    # General educational question MUST NOT trigger integration preflight.
    edu = classify_repository_intent("Explain how GitHub OAuth works.")
    assert edu.intent == "general_knowledge"
    assert edu.is_platform_task is False
    assert edu.is_repository_task is False
    assert edu.should_run_preflight is False


def test_resolve_integration_state_separates_config_from_connection():
    # 1. Missing API key in process, present only in .env.
    s_unloaded = resolve_integration_state(
        provider="composio",
        process_key_configured=False,
        dotenv_key_present=True,
    )
    assert s_unloaded["provider_configuration"]["state"] == "not_configured"
    assert s_unloaded["provider_configuration"]["dotenv_key_present_unloaded"] is True
    assert s_unloaded["user_connection"]["state"] == "not_configured"

    # 2. Configured API key MUST NOT be reported as a connected GitHub account.
    s_cfg_no_conn = resolve_integration_state(
        provider="github",
        process_key_configured=True,
        connection_records=[],
    )
    assert s_cfg_no_conn["provider_configuration"]["state"] == "configured"
    assert s_cfg_no_conn["user_connection"]["state"] == "connection_required"
    assert s_cfg_no_conn["user_connection"]["active_connection_count"] == 0

    # 3. Connected GitHub account.
    s_conn = resolve_integration_state(
        provider="github",
        process_key_configured=True,
        connection_records=[
            {"connection_id": "conn_1", "provider_id": "github", "status": "CONNECTED", "account_label": "octocat"}
        ],
        capability_entries=[{"capability_id": "composio.github.read", "availability": "AVAILABLE"}],
    )
    assert s_conn["user_connection"]["state"] == "connected"
    assert s_conn["user_connection"]["active_connection_count"] == 1
    assert s_conn["capability_availability"]["catalog_entries"] == 1
    assert s_conn["authorization"]["writes_enabled"] is False

    # 4. Expired connection.
    s_exp = resolve_integration_state(
        provider="github",
        process_key_configured=True,
        connection_records=[{"connection_id": "conn_2", "provider_id": "github", "status": "EXPIRED"}],
    )
    assert s_exp["user_connection"]["state"] == "expired"

    # 5. Failed provider lookup -> error/unknown, never connected.
    s_err = resolve_integration_state(
        provider="composio",
        process_key_configured=True,
        lookup_error="TimeoutError",
    )
    assert s_err["provider_configuration"]["state"] == "error"
    assert s_err["user_connection"]["state"] == "unknown"
    assert s_err["lookup_error"] == "TimeoutError"

    # 6. Emergency halt blocks authorization layer.
    s_ks = resolve_integration_state(
        provider="github",
        process_key_configured=True,
        kill_switch_state="emergency_halt",
    )
    assert s_ks["authorization"]["blocked"] is True


def test_env_loader_precedence_and_secret_safety(tmp_path):
    secret_val = "sk_fake_do_not_expose_12345"
    (tmp_path / ".env").write_text(
        f"# comment\nCOMPOSIO_API_KEY={secret_val}\nEMPTY_VAR=\nQUOTED_VAR=\"hello\"\n",
        encoding="utf-8",
    )
    assert dotenv_key_presence("COMPOSIO_API_KEY", repo_root=tmp_path) is True
    assert dotenv_key_presence("EMPTY_VAR", repo_root=tmp_path) is False
    assert dotenv_key_presence("MISSING_VAR", repo_root=tmp_path) is False

    # Loads when absent; never returns secret values in report.
    env: dict[str, str] = {}
    res = load_local_env(repo_root=tmp_path, env=env, allow_in_tests=True)
    assert res["loaded"] is True
    assert env["COMPOSIO_API_KEY"] == secret_val
    assert env["QUOTED_VAR"] == "hello"
    assert secret_val not in str(res)

    # Explicit process env ALWAYS takes precedence (including empty string).
    env2 = {"COMPOSIO_API_KEY": "explicit_override"}
    res2 = load_local_env(repo_root=tmp_path, env=env2, allow_in_tests=True)
    assert env2["COMPOSIO_API_KEY"] == "explicit_override"
    assert "COMPOSIO_API_KEY" not in res2["loaded_keys"]

    # Skipped in production mode.
    env3 = {"MERCURIVOPS_PERSISTENCE_MODE": "production"}
    res3 = load_local_env(repo_root=tmp_path, env=env3, allow_in_tests=True)
    assert res3["loaded"] is False
    assert res3["reason"] == "skipped_in_production"
    assert "COMPOSIO_API_KEY" not in env3


def test_supervisor_prompt_forbids_generic_tutorials_for_platform_questions():
    assert "Runtime capability & integration preflight" in SUPERVISOR_SYSTEM_PROMPT
    assert "PAT" in SUPERVISOR_SYSTEM_PROMPT
    assert "managed integration flow" in SUPERVISOR_SYSTEM_PROMPT
    assert "provider configuration" in SUPERVISOR_SYSTEM_PROMPT
    assert "active user account connection" in SUPERVISOR_SYSTEM_PROMPT


def test_revoked_connection_state_and_owner_id_column():
    from foundation.store import SelfServiceConnectionRecord

    # Regression: actual ownership column is owner_id (not user_id).
    assert hasattr(SelfServiceConnectionRecord, "owner_id")
    assert not hasattr(SelfServiceConnectionRecord, "user_id")

    # REVOKED connection must stay distinct as "revoked" and never count as active/connected.
    state = resolve_integration_state(
        provider="github",
        process_key_configured=False,
        dotenv_key_present=True,
        connection_records=[
            {"connection_id": "conn_rev", "provider_id": "github", "status": "REVOKED", "account_label": "octocat"}
        ],
    )
    assert state["provider_configuration"]["state"] == "not_configured"
    assert state["provider_configuration"]["dotenv_key_present_unloaded"] is True
    assert state["user_connection"]["state"] == "revoked"
    assert state["user_connection"]["active_connection_count"] == 0
    assert state["user_connection"]["connections"][0]["status"] == "revoked"


def test_is_safe_model_answer_placeholders_vs_real_secrets():
    from foundation.agent_runtime.runtime import is_safe_model_answer

    # Legitimate educational / placeholder examples pass.
    assert is_safe_model_answer("Use header: Authorization: Bearer <access_token>") is True
    assert is_safe_model_answer("Example: Bearer YOUR_GITHUB_TOKEN") is True
    assert is_safe_model_answer('Configure client_secret="your_client_secret" in your app.') is True
    assert is_safe_model_answer('Set token="YOUR_TOKEN" and GITHUB_APP_ID in settings.') is True
    assert is_safe_model_answer("GitHub OAuth exchanges a temporary code for an access_token.") is True

    # Real secret-like values remain STRICTLY blocked.
    assert is_safe_model_answer("ghp_1234567890abcdef1234567890abcdef1234") is False
    assert is_safe_model_answer("github_pat_11ABCDEFG_realSecretTokenValue") is False
    assert is_safe_model_answer("sk-1234567890abcdef12345678") is False
    assert is_safe_model_answer("AKIAIOSFODNN7EXAMPLE") is False
    assert is_safe_model_answer("-----BEGIN RSA PRIVATE KEY-----") is False
    assert is_safe_model_answer("Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.real") is False
    assert is_safe_model_answer('secret="realProdSecret9876"') is False

    # Mixed educational text containing BOTH placeholder AND real secret MUST be blocked.
    assert is_safe_model_answer(
        "Use Authorization: Bearer <access_token> — example leaked: ghp_1234567890abcdef1234567890abcdef1234"
    ) is False

    # Synthetic bracketed placeholders pass.
    assert is_safe_model_answer("Authorization: Bearer [EXAMPLE_ACCESS_TOKEN]") is True
    assert is_safe_model_answer('client_secret="[EXAMPLE_CLIENT_SECRET]"') is True

    # Realistic gho_ prefix stays strictly blocked.
    assert is_safe_model_answer("Example: gho_16C7e42F292c6912E7710c838347Ae178B4a") is False


def test_wp1_enforce_managed_connection_response_blocks_pat_ssh_fallback():
    from foundation.agent_runtime.repository_intent import enforce_managed_connection_response

    state = resolve_integration_state(
        provider="github",
        process_key_configured=False,
        dotenv_key_present=True,
        connection_records=[],
    )
    pat_prose = (
        "1. Create a GitHub Personal Access Token (PAT) with repo scope.\n"
        "2. Paste it into GITHUB_TOKEN or run ssh-keygen."
    )
    out = enforce_managed_connection_response(
        pat_prose,
        intent="integration_connection",
        integration_state=state,
        connection_flow_route="/workspaces/ws_1/managed-integrations/github/connect-link",
    )
    assert "Personal Access Token" not in out
    assert "ssh-keygen" not in out
    assert "not_configured" in out
    assert "connection_required" in out or "disconnected" in out
    assert "/workspaces/ws_1/managed-integrations/github/connect-link" in out

    # General educational answer is NOT rewritten.
    edu = "OAuth uses a Personal Access Token comparison for learning."
    assert enforce_managed_connection_response(
        edu,
        intent="general_knowledge",
        integration_state=state,
        connection_flow_route="/workspaces/ws_1/managed-integrations/github/connect-link",
    ) == edu


def test_wp3_cross_workspace_connection_isolation(tmp_path):
    from sqlalchemy import select

    from foundation.store import (
        Base,
        Organization,
        SelfServiceConnectionRecord,
        User,
        Workspace,
        database,
    )

    engine, factory = database(f"sqlite:///{tmp_path / 'wp3_iso.db'}")
    Base.metadata.create_all(engine)
    with factory.begin() as db:
        db.add(User(id="usr_1", identity="email:u1@example.com", label="u1", password=None))
        db.add(User(id="usr_2", identity="email:u2@example.com", label="u2", password=None))
        db.add(Organization(id="org_1", name="Org 1", kind="PERSONAL"))
        db.flush()
        db.add(Workspace(id="ws_personal", organization_id="org_1", name="Personal workspace"))
        db.add(Workspace(id="ws_test1", organization_id="org_1", name="test1"))
        db.flush()
        db.add(
            SelfServiceConnectionRecord(
                id="conn_personal_rev",
                workspace_id="ws_personal",
                project_id=None,
                owner_id="usr_1",
                provider_id="github",
                ownership_scope="PERSONAL",
                route="DIRECT_PROVIDER",
                credential_ref="",
                status="REVOKED",
                revision=2,
                connection_json="{}",
                updated_at=1700000000,
            )
        )
    with factory() as db:
        # Different workspace (test1) MUST return 0 rows even for same owner_id.
        other_ws_rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == "ws_test1",
                SelfServiceConnectionRecord.owner_id == "usr_1",
            )
        ).all()
        assert other_ws_rows == []

        # Same workspace, different owner MUST return 0 rows.
        other_owner_rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == "ws_personal",
                SelfServiceConnectionRecord.owner_id == "usr_2",
            )
        ).all()
        assert other_owner_rows == []

        # Exact workspace + owner returns the REVOKED record accurately.
        own_rows = db.scalars(
            select(SelfServiceConnectionRecord).where(
                SelfServiceConnectionRecord.workspace_id == "ws_personal",
                SelfServiceConnectionRecord.owner_id == "usr_1",
            )
        ).all()
        assert len(own_rows) == 1
        assert own_rows[0].status == "REVOKED"
    engine.dispose()
