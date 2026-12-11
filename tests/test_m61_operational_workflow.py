from pathlib import Path

from foundation.v3.operational_workflow import (
    EngineeringRecords,
    compose_operational_workflow,
    onboard_source,
    select_deployment_strategy,
)

SAMPLE_APP = str(Path("lab/sample-app").resolve())


def _engineering(status="RECOMMENDED"):
    return EngineeringRecords(
        source_revision="rev-m61", requirements_revision=1, recommended_candidate_id="c1",
        decision_id="d1", artifact_bundle_id="b1", workflow_status=status,
    )


def test_reference_source_onboarding():
    source = onboard_source(SAMPLE_APP)
    assert source.framework == "fastapi"
    assert source.entry_point == "app.py"
    assert source.health_path == "/health"
    assert source.expected_marker == "lab-sample-app"
    assert len(source.source_digest) == 64


def test_adaptive_strategy_selection_contrasting_cases():
    source = onboard_source(SAMPLE_APP)
    local = select_deployment_strategy(source, {}, _engineering())
    assert local.strategy == "local_process" and local.executable is True
    container = select_deployment_strategy(source, {"deployment": "container-only"}, _engineering())
    assert container.strategy == "container"
    assert container.executable is False and container.blocked_reason == "container_runtime_unavailable"
    container_ok = select_deployment_strategy(source, {"deployment": "container-only", "container_runtime_available": True}, _engineering())
    assert container_ok.strategy == "container" and container_ok.executable is True


def test_operational_composition_runs_engineering_and_produces_proposal():
    record = compose_operational_workflow(
        workflow_id="wf1", workspace_id="ws", project_id="proj", source_dir=SAMPLE_APP, constraints={},
        now=1, working_dir=SAMPLE_APP,
    )
    assert record.status == "EXECUTION_READY"
    assert record.strategy.strategy == "local_process"
    assert record.engineering.requirements_revision >= 1
    assert record.engineering.source_revision == "rev-m61"
    assert record.proposal is not None and record.proposal.operation == "local.process.launch"
    assert record.proposal.identity.source_digest == record.source.source_digest


def test_operational_composition_blocked_for_container_only():
    record = compose_operational_workflow(
        workflow_id="wf2", workspace_id="ws", project_id="proj", source_dir=SAMPLE_APP,
        constraints={"deployment": "container-only"}, now=1, working_dir=SAMPLE_APP,
    )
    assert record.status == "BLOCKED"
    assert record.proposal is None
    assert record.strategy.blocked_reason == "container_runtime_unavailable"
