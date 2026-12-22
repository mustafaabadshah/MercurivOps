from __future__ import annotations

from foundation.agent_runtime.repository_intent import (
    classify_repository_intent,
    enforce_managed_connection_response,
    resolve_integration_state,
)


def test_local_directory_path_intent_detected() -> None:
    win_res = classify_repository_intent(r"Analyze E:\MM Office\my-ml-service and plan Docker deployment")
    assert win_res.intent == "local_directory_task"
    assert win_res.is_platform_task is True
    assert win_res.recommended_specialist == "repository_intelligence"
    assert win_res.local_directory_path == r"E:\MM Office\my-ml-service"
    assert win_res.to_dict()["local_directory_path"] == r"E:\MM Office\my-ml-service"

    unix_res = classify_repository_intent("Inspect ~/projects/ml-api for Kubernetes deployment")
    assert unix_res.intent == "local_directory_task"
    assert unix_res.is_platform_task is True
    assert unix_res.local_directory_path == "~/projects/ml-api"


def test_github_url_not_misclassified_as_local_dir() -> None:
    res = classify_repository_intent("Inspect https://github.com/mustafaabadshah/Multi-Agent-AI-Chess-Arena")
    assert res.intent == "repository_investigation"
    assert res.is_repository_task is True


def test_opt_in_composio_wording_mentions_managed_mode() -> None:
    state = resolve_integration_state(
        provider="composio",
        process_key_configured=False,
        dotenv_key_present=True,
        execution_mode="direct",
    )
    assert state["provider_configuration"]["opt_in_requires_managed_mode"] is True

    rewritten = enforce_managed_connection_response(
        "Use a Personal Access Token (PAT) instead.",
        intent="integration_status",
        integration_state=state,
        connection_flow_route="/workspaces/ws1/managed-integrations/composio/connect-link",
    )
    assert "MERCURIVOPS_MANAGED_EXECUTION_MODE=session" in rewritten
    assert "restarting alone will not load it" in rewritten


def test_local_grants_route_helpers() -> None:
    import pytest
    from foundation.routes.local_grants import (
        build_local_dir_preflight_payload,
        filter_grant_capabilities,
        format_grant_audit_label,
        normalize_canonical_root,
    )

    assert normalize_canonical_root(r"  E:\MM Office\App  ") == r"E:\MM Office\App"
    with pytest.raises(ValueError):
        normalize_canonical_root("   ")

    assert filter_grant_capabilities(["UNKNOWN"]) == ["READ_PROJECT"]
    caps = filter_grant_capabilities(["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE", "BOGUS"])
    assert caps == ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE"]
    assert format_grant_audit_label(["READ_PROJECT"]) == "read-only directory grant"
    assert format_grant_audit_label(caps) == "directory grant (READ_PROJECT, WRITE_EXECUTION_WORKSPACE)"

    p0 = build_local_dir_preflight_payload(workspace_id="ws1", detected_path=r"E:\app", active_device_count=0)
    assert "Enroll a local device" in p0["next_action"]
    p1 = build_local_dir_preflight_payload(workspace_id="ws1", detected_path=r"E:\app", active_device_count=2)
    assert "Attach an existing LocalDirectoryGrant" in p1["next_action"]
