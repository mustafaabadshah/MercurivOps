from __future__ import annotations

from types import SimpleNamespace

import pytest

from foundation.agent_runtime.plan_validator import run_safe_local_plan_validation
from foundation.routes.devices import serialize_enrolled_device


def test_serialize_enrolled_device() -> None:
    dev = SimpleNamespace(
        id="dev_1",
        display_name="Dev Laptop",
        os_family="windows",
        arch="x86_64",
        agent_version="1.0.0",
        status="online",
        last_seen_at=1700000000,
        capabilities_json='["READ_PROJECT"]',
        environment_json='{"python":"3.12"}',
    )
    out = serialize_enrolled_device(dev)
    assert out["id"] == "dev_1"
    assert out["capabilities"] == ["READ_PROJECT"]
    assert out["environment"] == {"python": "3.12"}


def test_plan_validator_requires_approved_grant(tmp_path) -> None:
    with pytest.raises(PermissionError):
        run_safe_local_plan_validation(
            plan_id="plan_1",
            plan_digest="abc123",
            canonical_root=tmp_path,
            grant_approved=False,
        )


def test_plan_validator_verified_success_and_receipt_digest(tmp_path) -> None:
    (tmp_path / "Dockerfile").write_text("FROM python:3.12-slim\nCMD ['python']\n", encoding="utf-8")
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  api:\n    build: .\n  db:\n    image: postgres:16\n",
        encoding="utf-8",
    )
    wf = tmp_path / ".github" / "workflows"
    wf.mkdir(parents=True)
    (wf / "ci.yml").write_text("name: CI\non: [push]\n", encoding="utf-8")

    receipt = run_safe_local_plan_validation(
        plan_id="plan_1",
        plan_digest="digest_1",
        canonical_root=tmp_path,
        grant_approved=True,
    )
    assert receipt["overall_status"] == "VERIFIED_SUCCESS"
    assert receipt["read_only"] is True
    assert len(receipt["receipt_digest"]) == 64
    compose_check = next(c for c in receipt["checks"] if c["check"] == "compose_check")
    assert compose_check["services"] == ["api", "db"]


def test_plan_validator_warns_on_literal_env_secret_and_missing_ci(tmp_path) -> None:
    (tmp_path / "Dockerfile").write_text("FROM python:3.12\nENV API_KEY=real_literal_secret\n", encoding="utf-8")
    receipt = run_safe_local_plan_validation(
        plan_id="plan_2",
        plan_digest="digest_2",
        canonical_root=tmp_path,
        grant_approved=True,
    )
    assert receipt["overall_status"] == "PARTIAL_COMPLETION"
    docker_check = next(c for c in receipt["checks"] if c["check"] == "dockerfile_check")
    assert docker_check["status"] == "warn"
    ci_check = next(c for c in receipt["checks"] if c["check"] == "ci_workflow_check")
    assert ci_check["status"] == "gap"
