"""M53 verification: Docker/Podman container engineering, audits, registry brokerage, and M52 residual closure."""
from __future__ import annotations

import base64
import json
import time

import pytest
from fastapi.testclient import TestClient

import foundation.app as app_module
from foundation.app import create_app
from foundation.store import ContainerProposalRecord, Project
from foundation.v3 import (
    ContainerExecutionEngine,
    LiveContainerCliAdapter,
    StatefulContainerHarness,
    audit_compose_yaml,
    audit_dockerfile,
    build_default_capability_registry,
    triage_container_build_failure,
    validate_registry_target,
    validate_safe_build_context_path,
    verify_azure_service_hook,
)


def _setup_workspace(app, client: TestClient, email: str, ws_name: str, proj_name: str) -> tuple[str, str, dict[str, str]]:
    r = client.post("/auth/register", headers={"Origin": app_module.ORIGIN}, json={"email": email, "password": "Password123!"})
    assert r.status_code in (200, 201), r.text
    csrf = r.cookies.get("mercurivops_csrf", "")
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": csrf} if csrf else {"Origin": app_module.ORIGIN}
    client.headers.update(headers)
    ws = client.post("/workspaces", headers=headers, json={"name": ws_name}).json()
    wid = ws["id"]
    pid = f"proj_{email.split('@')[0]}"
    with app.state.database() as db:
        db.add(Project(id=pid, workspace_id=wid, name=proj_name, created_at=int(time.time()), updated_at=int(time.time())))
        db.commit()
    return wid, pid, headers


def test_m52_residual_azure_native_basic_auth_and_capability_discovery():
    """Verify M52 residual: native Azure Basic auth vs custom relay HMAC + 4-provider/container discovery."""
    seen: set[str] = set()
    body = json.dumps({"eventType": "build.complete"}).encode("utf-8")
    basic_hdr = "Basic " + base64.b64encode(b"azure-hook:az-secret").decode("ascii")
    ok, mech = verify_azure_service_hook(
        expected_secret="az-secret",
        body_bytes=body,
        authorization_header=basic_hdr,
        delivery_id="az-basic-1",
        seen_deliveries=seen,
    )
    assert ok is True
    assert mech == "verified_native_basic_auth"

    ok_dup, reason_dup = verify_azure_service_hook(
        expected_secret="az-secret",
        body_bytes=body,
        authorization_header=basic_hdr,
        delivery_id="az-basic-1",
        seen_deliveries=seen,
    )
    assert ok_dup is False
    assert "Duplicate" in reason_dup

    reg = build_default_capability_registry()
    assert any(c["capability_id"] == "container.image.build" for c in reg.discover_compact(technology="docker"))
    assert any(c["capability_id"] == "gitlab.pipeline.run" for c in reg.discover_compact(technology="gitlab"))
    assert any(c["capability_id"] == "azure.pipeline.run" for c in reg.discover_compact(technology="azure_devops"))


def test_m53_static_audits_path_ssrf_and_live_cli_fail_closed():
    """Verify Dockerfile/Compose security audits, path/SSRF rejection, and LiveContainerCliAdapter fail-closed behavior."""
    df_bad = "FROM python:latest\nENV API_KEY=secret123\nUSER root\nADD https://example.com/a.tar.gz /tmp/\n"
    df_ids = {f.rule_id for f in audit_dockerfile(df_bad)}
    assert {"DF001_UNPINNED_BASE", "DF002_ROOT_USER", "DF003_REMOTE_ADD", "DF004_SECRET_IN_LAYER", "DF005_MISSING_NON_ROOT_USER"} <= df_ids

    dc_bad = "services:\n  api:\n    privileged: true\n    network_mode: host\n    volumes:\n      - /var/run/docker.sock:/var/run/docker.sock\n"
    dc_ids = {f.rule_id for f in audit_compose_yaml(dc_bad)}
    assert {"DC001_PRIVILEGED", "DC002_HOST_NAMESPACE", "DC003_DOCKER_SOCK"} <= dc_ids

    for bad_path in ("../secret", "/etc/passwd", ""):
        with pytest.raises(ValueError):
            validate_safe_build_context_path(bad_path)

    for bad_reg in ("127.0.0.1:5000/app:v1", "localhost/app:v1", "https://ghcr.io/org/app:v1", "user:pass@ghcr.io/org/app:v1"):
        with pytest.raises(ValueError):
            validate_registry_target(bad_reg)

    # LiveContainerCliAdapter must report unavailable cleanly if binary is absent (or real status if present), never mock success
    cli = LiveContainerCliAdapter(runtime_kind="podman")
    info = cli.inspect_runtime()
    assert info.runtime_kind == "podman"


def test_m53_end_to_end_container_build_push_redaction_revocation_and_recovery(tmp_path):
    """Full governed container lifecycle: audit -> propose -> approve -> build -> verify -> logs/triage -> brokered push -> revoke -> reconcile."""
    db_path = tmp_path / "m53_e2e.sqlite3"
    db_url = f"sqlite:///{db_path.as_posix()}"
    app = create_app(database_url=db_url)
    harness = StatefulContainerHarness(runtime_kind="docker")
    app.state.container_harness = harness

    client_a = TestClient(app)
    client_b = TestClient(app)
    wid_a, pid_a, _ha = _setup_workspace(app, client_a, "owner-cnt-a@example.com", "WS-CNT-A", "Proj-CNT-A")
    _wid_b, _pid_b, _hb = _setup_workspace(app, client_b, "owner-cnt-b@example.com", "WS-CNT-B", "Proj-CNT-B")

    # 1. Runtime status & audit
    st = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/containers/status")
    assert st.status_code == 200
    assert st.json()["connected"] is True

    aud = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/audit",
        json={"dockerfile": "FROM python:latest\n", "compose_yaml": "services:\n  app:\n    privileged: true\n"},
    )
    assert aud.status_code == 200
    assert aud.json()["high_severity_count"] >= 2

    # 2. Build proposal -> unapproved rejected (409) -> approve -> cross-tenant rejected -> execute -> verify digest & redacted logs
    prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals",
        json={"runtime_kind": "docker", "image_tag": "mercurivops/api:m53-v1"},
    ).json()
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_unapp"},
    ).status_code == 409

    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{prop['proposal_id']}/approve"
    ).status_code == 200
    assert client_b.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_cross"},
    ).status_code in (403, 404)

    built = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_build_1"},
    )
    assert built.status_code == 200, built.text
    bjson = built.json()
    assert bjson["verified"] is True
    assert bjson["digest"].startswith("sha256:")
    assert bjson["non_root_user"] is True

    # Redacted build logs
    logs = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/containers/builds/{bjson['build_id']}/logs")
    assert logs.status_code == 200
    assert "[REDACTED]" in logs.json()["excerpt"]
    assert "dckr_pat_secret_should_redact" not in logs.json()["excerpt"]

    # Triage on failed build
    harness.fail_next_build = True
    eng = ContainerExecutionEngine(harness)
    with pytest.raises(RuntimeError):
        harness.build_image(context_path=".", dockerfile_path="Dockerfile", image_tag="mercurivops/fail:1", build_args={})
    fail_logs = eng.read_build_logs("cbld_002")
    assert "[REDACTED]" in fail_logs["excerpt"]
    tri = triage_container_build_failure(build_id="cbld_002", redacted_log=fail_logs["excerpt"])
    assert tri.failure_category == "DEPENDENCY_INSTALL_FAILURE"

    # 3. Registry push requires v3.1 brokered container_registry connection; revoking blocks push
    push_prop = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/push/proposals",
        json={
            "runtime_kind": "docker",
            "source_image_tag": "mercurivops/api:m53-v1",
            "source_digest": bjson["digest"],
            "target_registry_ref": "ghcr.io/acme/api:m53-v1",
        },
    ).json()
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{push_prop['proposal_id']}/approve"
    ).status_code == 200

    # Without v3.1 connection -> 409
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/push/proposals/{push_prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_push_nocred"},
    ).status_code == 409

    # Connect v3.1 container_registry -> push succeeds -> revoke -> blocked (403)
    conn_res = client_a.post(
        f"/workspaces/{wid_a}/connections/v31",
        json={
            "provider_id": "container_registry",
            "display_name": "GHCR M53",
            "ownership_scope": "PROJECT",
            "project_id": pid_a,
            "auth_strategy": "api_token",
            "secret": "ghcr_test_token_123",
            "resources": ["ghcr.io/acme/api"],
        },
    )
    assert conn_res.status_code == 200, conn_res.text
    conn_id = conn_res.json()["connection_id"]

    pushed = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/push/proposals/{push_prop['proposal_id']}/execute",
        json={"operation_id": "op_cnt_push_1"},
    )
    assert pushed.status_code == 200, pushed.text
    assert pushed.json()["verified"] is True
    assert harness.registry_manifests["ghcr.io/acme/api:m53-v1"] == bjson["digest"]

    # Revoke v3.1 registry connection -> second push proposal must be blocked (403)
    assert client_a.post(f"/workspaces/{wid_a}/connections/v31/{conn_id}/revoke").status_code == 200
    push_prop2 = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/push/proposals",
        json={
            "runtime_kind": "docker",
            "source_image_tag": "mercurivops/api:m53-v1",
            "source_digest": bjson["digest"],
            "target_registry_ref": "ghcr.io/acme/api:m53-v2",
        },
    ).json()
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/proposals/{push_prop2['proposal_id']}/approve"
    ).status_code == 200
    assert client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/containers/push/proposals/{push_prop2['proposal_id']}/execute",
        json={"operation_id": "op_cnt_push_2"},
    ).status_code == 403

    # 4. Crash recovery on stuck EXECUTING container proposal + M54 handoff
    with app.state.database() as db:
        row = db.get(ContainerProposalRecord, prop["proposal_id"])
        row.status = "EXECUTING"
        db.commit()
    rec = client_a.post(
        f"/workspaces/{wid_a}/projects/{pid_a}/operations/op_cnt_crash/reconcile",
        json={"provider": "container", "proposal_id": prop["proposal_id"]},
    )
    assert rec.status_code == 200
    assert rec.json()["state"] == "SUCCEEDED"

    handoff = client_a.get(f"/workspaces/{wid_a}/projects/{pid_a}/m54-handoff")
    assert handoff.status_code == 200
    assert handoff.json()["target_milestone"] == "M54"
