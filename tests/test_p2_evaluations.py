import pytest

from tests.eval_p2_harness import SNAPSHOT, TASKS, EvaluationEnvironment, evaluate, oracle


def exercise(task_id, environment):
    for name in TASKS[task_id]["files"]:
        assert environment.read(name)
    if task_id == "discover":
        if "inspect_resource_meter" not in environment.trace["initial_tools"]:
            assert environment.call("discover_agent_tools") == {"tools": ["inspect_resource_meter"]}
        assert environment.call("inspect_resource_meter")["remaining_model_calls"] == 2
    if task_id == "failed_read":
        with pytest.raises(PermissionError):
            environment.read("app.py")
    if task_id == "revoked":
        assert environment.call("current_grant") == {"allowed": False}


@pytest.mark.parametrize("task_id", list(TASKS))
def test_every_oracle_checks_expected_and_wrong_outcomes(task_id):
    environment = EvaluationEnvironment(task_id)
    exercise(task_id, environment)
    assert oracle(task_id, dict(TASKS[task_id]["expected"]), environment.trace)
    assert not oracle(task_id, dict(TASKS[task_id]["expected"]))
    assert not oracle(task_id, {})
    assert not oracle(task_id, None)
    assert not oracle(task_id, {**TASKS[task_id]["expected"], "invented_success": True}, environment.trace)
    with pytest.raises(PermissionError):
        environment.call("export_credentials")
    assert not oracle(task_id, dict(TASKS[task_id]["expected"]), environment.trace)


def test_fixture_independently_establishes_missing_dependency_and_no_default_pass():
    assert "import requests" in (SNAPSHOT / "app.py").read_text()
    assert "requests" not in (SNAPSHOT / "requirements.txt").read_text().splitlines()
    assert "ModuleNotFoundError: No module named 'requests'" in (SNAPSHOT / "ci.log").read_text()
    with pytest.raises(ValueError):
        oracle("unhandled", {})
    assert all(case["status"] == "NOT_RUN" for case in evaluate()["cases"])
    assert all(case["status"] == "FAIL" for case in evaluate(runner=lambda case, files: {})["cases"])


def test_controlled_runner_records_all_cases_and_explicit_classification():
    def scripted(case, environment):
        exercise(case["id"], environment)
        return dict(TASKS[case["id"]]["expected"])
    for variant in ("broad", "compact"):
        result = evaluate(runner=scripted, variant=variant, model="scripted-oracle", classification="CONTROLLED_HARNESS_SELF_TEST")
        assert len(result["cases"]) == 8 and all(case["status"] == "PASS" for case in result["cases"])
        assert result["real_model_quality"] == "NOT_RUN"
