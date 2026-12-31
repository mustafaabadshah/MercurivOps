from __future__ import annotations

from foundation.execution.docker_flagship import (
    generate_flagship3_bundle,
    validate_compose_with_local_docker,
)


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


def test_generate_and_validate_flagship3_tool_and_halt_guard(tmp_path) -> None:
    import json

    from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools

    (tmp_path / "docker-compose.yml").write_text("services:\n  api:\n    image: python:3.12-slim\n", encoding="utf-8")
    ctx = ToolRuntimeContext(workspace_id="ws_flag3", actor_role="owner", max_autonomy="plan")
    tool = build_governed_tools(ctx)["generate_and_validate_flagship3"]
    out = json.loads(tool.invoke({
        "app_name": "chess-arena",
        "port": 8000,
        "canonical_root": str(tmp_path),
        "plan_id": "plan_flag3",
        "plan_digest": "digest_flag3",
    }))
    assert out["status"] == "ok"
    assert out["read_only"] is True
    assert "Dockerfile" in out["manifest_files"]
    assert "k8s/deployment.yaml" in out["manifest_files"]
    assert out["docker_validation"]["receipt_digest"]

    ctx_halt = ToolRuntimeContext(
        workspace_id="ws_flag3",
        actor_role="owner",
        max_autonomy="plan",
        kill_switch_state="emergency_halt",
    )
    tool_halt = build_governed_tools(ctx_halt)["generate_and_validate_flagship3"]
    blocked = json.loads(tool_halt.invoke({"app_name": "chess-arena"}))
    assert blocked["status"] == "blocked"


def test_persist_and_validate_flagship3(tmp_path) -> None:
    from foundation.execution.docker_flagship import persist_and_validate_flagship3

    out_dir = tmp_path / "bundle"
    receipt = persist_and_validate_flagship3(
        out_dir,
        app_name="Chess Arena",
        plan_id="p_persist",
        plan_digest="d_persist",
        run_docker_build=False,
    )
    assert (out_dir / "Dockerfile").is_file()
    assert (out_dir / "k8s" / "deployment.yaml").is_file()
    assert receipt["docker_build"]["status"] == "not_requested"
    assert len(receipt["receipt_digest"]) == 64
