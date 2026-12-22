from __future__ import annotations

import pytest

from foundation.execution.docker_flagship import (
    generate_flagship3_bundle,
    validate_compose_with_local_docker,
)
from foundation.orchestration.workflow_contract import (
    InvalidWorkflowTransition,
    WorkflowState,
    transition_workflow,
)


def test_workflow_contract_happy_path_and_approval_gate() -> None:
    t1 = transition_workflow(
        workflow_id="wf_1",
        current=WorkflowState.CREATED,
        target=WorkflowState.CONTEXT_RESOLVED,
        reason="context resolved",
        actor="system",
    )
    assert t1.to_state == WorkflowState.CONTEXT_RESOLVED

    # Cannot skip AWAITING_APPROVAL -> COMPLETED
    with pytest.raises(InvalidWorkflowTransition):
        transition_workflow(
            workflow_id="wf_1",
            current=WorkflowState.AWAITING_APPROVAL,
            target=WorkflowState.COMPLETED,
            reason="bypass",
            actor="agent",
        )

    # Cannot execute from AWAITING_APPROVAL without approval_digest
    with pytest.raises(InvalidWorkflowTransition):
        transition_workflow(
            workflow_id="wf_1",
            current=WorkflowState.AWAITING_APPROVAL,
            target=WorkflowState.EXECUTING,
            reason="missing digest",
            actor="human",
        )

    t_exec = transition_workflow(
        workflow_id="wf_1",
        current=WorkflowState.AWAITING_APPROVAL,
        target=WorkflowState.EXECUTING,
        reason="human approved",
        actor="owner_1",
        approval_digest="abc123digest",
    )
    assert t_exec.approval_digest == "abc123digest"


def test_flagship3_bundle_contains_nonroot_manifests() -> None:
    bundle = generate_flagship3_bundle("Chess Arena", port=8000)
    assert set(bundle.keys()) == {
        "Dockerfile",
        "docker-compose.yml",
        "k8s/deployment.yaml",
        "k8s/service.yaml",
        ".github/workflows/ci.yml",
    }
    assert "USER appuser" in bundle["Dockerfile"]
    assert "runAsNonRoot: true" in bundle["k8s/deployment.yaml"]
    assert "docker compose config --quiet" in bundle[".github/workflows/ci.yml"]


def test_validate_compose_with_local_docker(tmp_path) -> None:
    compose = tmp_path / "docker-compose.yml"
    compose.write_text("services:\n  api:\n    image: python:3.12-slim\n", encoding="utf-8")
    receipt = validate_compose_with_local_docker(
        tmp_path,
        plan_id="p_flag3",
        plan_digest="d_flag3",
    )
    assert receipt["read_only"] is True
    assert len(receipt["receipt_digest"]) == 64
    assert receipt["validation"]["status"] in {"pass", "not_run", "fail"}
