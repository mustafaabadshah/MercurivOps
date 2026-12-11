from foundation.v3.gitops_engineering import GitOpsApplication, compare_desired_live, prepare_gitops_change
from foundation.v3.helm_engineering import generate_chart, inspect_chart, release_plan, validate_chart

APP = GitOpsApplication(
    repository="fixture/manifests", base_commit="a" * 40, manifest_path="apps/web/deployment.yaml",
    target_cluster="reviewed-cluster", namespace="staging", resource_kind="Deployment", resource_name="web",
    desired_sha256="b" * 64,
)


def test_helm_chart_generation_validation_and_plan():
    chart = generate_chart({"name": "web", "version": "0.1.0", "replicas": 2, "port": 8080, "image": "fixture/web:1"})
    assert chart.name == "web" and "templates/deployment.yaml" in chart.templates
    assert chart.values["replicaCount"] == 2
    problems = validate_chart(chart)
    assert problems == []
    plan = release_plan(chart, release_name="web", namespace="staging")
    assert plan.validation_status == "STATIC_VALIDATION"
    assert "helm_install" in plan.unsupported and "helm_upgrade" in plan.unsupported
    inspected = inspect_chart({"name": "web", "version": "0.1.0", "templates": ["templates/deployment.yaml"], "values": {"replicaCount": 1}})
    assert inspected.name == "web" and inspected.values == {"replicaCount": 1}


def test_gitops_drift_comparison():
    import json
    from hashlib import sha256

    def digest(value):
        return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    desired = {"kind": "Deployment", "metadata": {"name": "web"}, "spec": {"replicas": 2}}
    live = {"kind": "Deployment", "metadata": {"name": "web", "uid": "x", "resourceVersion": "1", "generation": 1},
            "spec": {"replicas": 2}, "status": {"readyReplicas": 2}}
    app = GitOpsApplication(**{**APP.model_dump(), "desired_sha256": digest(desired)})
    in_sync = compare_desired_live(app, desired=desired, live=live)
    assert in_sync.classification == "IN_SYNC"
    drift = compare_desired_live(app, desired={"kind": "Deployment", "metadata": {"name": "web"}, "spec": {"replicas": 3}}, live=live)
    assert drift.classification == "STALE_DESIRED_REVISION"
    drift_app = GitOpsApplication(**{**APP.model_dump(), "desired_sha256": digest({"kind": "Deployment", "metadata": {"name": "web"}, "spec": {"replicas": 3}})})
    material = compare_desired_live(drift_app, desired={"kind": "Deployment", "metadata": {"name": "web"}, "spec": {"replicas": 3}}, live=live)
    assert material.classification == "MATERIAL_DRIFT"
    missing = compare_desired_live(app, desired=desired, live=None)
    assert missing.classification == "INCOMPLETE_EVIDENCE"


def test_gitops_change_prepare():
    app = GitOpsApplication(**{**APP.model_dump(), "desired_sha256": "a" * 64})
    base = "spec:\n  replicas: 2\n"
    proposed = "spec:\n  replicas: 3\n"
    change = prepare_gitops_change(app, base_content=base, proposed_content=proposed)
    assert change.manifest_path == APP.manifest_path
    assert change.proposed_sha256 != change.base_sha256
    assert "-  replicas: 2" in change.diff and "+  replicas: 3" in change.diff
    import pytest
    with pytest.raises(ValueError):
        prepare_gitops_change(app, base_content=base, proposed_content=base)
