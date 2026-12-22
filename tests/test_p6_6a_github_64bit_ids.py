"""P6.6A regression tests: 64-bit GitHub run_id and check_suite_id contract remediation."""
from __future__ import annotations

import pytest

from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    MANAGED_GITHUB_TOOL_SCHEMAS,
    ComposioDenied,
    ComposioSessionAdapter,
    build_stateful_composio_harness,
    composio_user_id,
    validate_managed_tool_arguments,
)

INT64_MAX = 9_223_372_036_854_775_807
LIVE_RUN_ID = 49274835764
LARGE_CHECK_SUITE_ID = 98_765_432_101
WORKSPACE_ID = "ws-p6-6a"
USER_ID = "user-p6-6a"
REPO_NAME = "mustafaabadshah/mercurivops-p3l-staging"
REPO_ID = 1496225052


def _seeded_adapter():
    transport, state = build_stateful_composio_harness(
        external_account_id="mustafaabadshah",
        display_name="mustafaabadshah",
        repo_full_name=REPO_NAME,
        repository_id=REPO_ID,
        failing_run_id=LIVE_RUN_ID,
    )
    entity = composio_user_id(WORKSPACE_ID, USER_ID)
    state["accounts"]["ca_p66a"] = {
        "connected_account_id": "ca_p66a",
        "user_id": entity,
        "toolkit": {"slug": "github"},
        "status": "ACTIVE",
        "external_account_id": "mustafaabadshah",
        "display_name": "mustafaabadshah",
        "repositories": [{"repository_id": REPO_ID, "full_name": REPO_NAME}],
    }
    adapter = ComposioSessionAdapter(api_key="controlled-key", transport=transport)
    return adapter, state


def test_p6_6a_live_64bit_run_id_and_large_check_suite_id_execute_intact():
    adapter, state = _seeded_adapter()

    res_jobs = adapter.execute_governed_tool(
        workspace_id=WORKSPACE_ID,
        user_id=USER_ID,
        connected_account_id="ca_p66a",
        tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
        arguments={"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging", "run_id": LIVE_RUN_ID},
        authorized_repository_full_name=REPO_NAME,
        expected_repository_id=REPO_ID,
    )
    assert res_jobs["tool"] == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN"
    job_calls = [c for c in state["tool_calls"] if c["slug"] == "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN"]
    assert len(job_calls) == 1
    assert job_calls[0]["arguments"]["run_id"] == LIVE_RUN_ID
    assert isinstance(job_calls[0]["arguments"]["run_id"], int)

    res_runs = adapter.execute_governed_tool(
        workspace_id=WORKSPACE_ID,
        user_id=USER_ID,
        connected_account_id="ca_p66a",
        tool_slug="GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
        arguments={
            "owner": "mustafaabadshah",
            "repo": "mercurivops-p3l-staging",
            "check_suite_id": LARGE_CHECK_SUITE_ID,
        },
        authorized_repository_full_name=REPO_NAME,
        expected_repository_id=REPO_ID,
    )
    assert res_runs["tool"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
    run_calls = [c for c in state["tool_calls"] if c["slug"] == "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"]
    assert len(run_calls) == 1
    assert run_calls[0]["arguments"]["check_suite_id"] == LARGE_CHECK_SUITE_ID

    _, sanitized_max = validate_managed_tool_arguments(
        "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
        {"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging", "run_id": INT64_MAX},
    )
    assert sanitized_max["run_id"] == INT64_MAX


@pytest.mark.parametrize(
    "bad_value",
    [
        0,
        -1,
        -LIVE_RUN_ID,
        1.5,
        float(LIVE_RUN_ID),
        True,
        "49274835764",
        "1",
        INT64_MAX + 1,
    ],
)
@pytest.mark.parametrize(
    ("tool_slug", "field_name"),
    [
        ("GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN", "run_id"),
        ("GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY", "check_suite_id"),
    ],
)
def test_p6_6a_rejects_invalid_64bit_boundaries_before_vendor(tool_slug, field_name, bad_value):
    adapter, state = _seeded_adapter()
    args = {"owner": "mustafaabadshah", "repo": "mercurivops-p3l-staging", field_name: bad_value}

    with pytest.raises(ComposioDenied):
        validate_managed_tool_arguments(tool_slug, args)

    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id=WORKSPACE_ID,
            user_id=USER_ID,
            connected_account_id="ca_p66a",
            tool_slug=tool_slug,
            arguments=args,
            authorized_repository_full_name=REPO_NAME,
            expected_repository_id=REPO_ID,
        )
    assert state["tool_calls"] == []


def test_p6_6a_unexpected_arguments_and_unrelated_schemas_unchanged():
    adapter, state = _seeded_adapter()
    with pytest.raises(ComposioDenied):
        adapter.execute_governed_tool(
            workspace_id=WORKSPACE_ID,
            user_id=USER_ID,
            connected_account_id="ca_p66a",
            tool_slug="GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
            arguments={
                "owner": "mustafaabadshah",
                "repo": "mercurivops-p3l-staging",
                "run_id": LIVE_RUN_ID,
                "unexpected_field": "x",
            },
            authorized_repository_full_name=REPO_NAME,
            expected_repository_id=REPO_ID,
        )
    assert state["tool_calls"] == []

    assert set(MANAGED_GITHUB_TOOL_SCHEMAS.keys()) == set(ALLOWED_GITHUB_READ_TOOLS)
    assert MANAGED_GITHUB_TOOL_SCHEMAS["GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"].argument_constraints["per_page"] == (
        "int_range", 1, 100
    )
    assert MANAGED_GITHUB_TOOL_SCHEMAS["GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN"].argument_constraints["page"] == (
        "int_range", 1, 1_000_000
    )
    assert MANAGED_GITHUB_TOOL_SCHEMAS["GITHUB_GET_A_REPOSITORY"].argument_constraints == {}
