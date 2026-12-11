import sys
from pathlib import Path

import pytest

from foundation.v3.local_deployment import (
    LAUNCH,
    LocalDeploymentAdapter,
    LocalProcessIdentity,
    LocalProcessProposal,
)

SAMPLE_APP = str(Path("lab/sample-app").resolve())
PORT = 8765

def identity(port=PORT):
    return LocalProcessIdentity(
        workspace_id="ws", project_id="proj", source_digest="a" * 64, working_dir=SAMPLE_APP,
        command=["-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
        port=port, health_path="/health", expected_marker="lab-sample-app",
    )


@pytest.mark.multiprocess
def test_local_process_launch_health_and_cleanup(local_reference_port):
    adapter = LocalDeploymentAdapter(python_executable=sys.executable)
    identity_obj = identity(local_reference_port)
    launched = adapter.launch(identity_obj)
    assert launched["pid"] > 0

    def poll_health():
        for _ in range(20):
            try:
                observed = adapter.health(identity_obj)
                if observed["status"] == 200 and observed["marker"]:
                    return observed
            except Exception:
                pass
            import time
            time.sleep(0.2)
        raise AssertionError("The reference application did not become healthy.")

    observed = poll_health()
    assert observed["status"] == 200 and observed["marker"] is True
    assert "lab-sample-app" in observed["body"]

    terminated = adapter.terminate(launched["pid"], expected_creation=launched["creation"])
    assert terminated["terminated"] is True


def test_local_process_proposal_digest_is_stable():
    identity_obj = identity()
    proposal = LocalProcessProposal(identity=identity_obj, actor_id="u", policy_revision="p", deadline=1)
    assert proposal.digest() == proposal.digest()
    assert proposal.operation == LAUNCH


def test_gate_e_source_revalidation_denies_changed_source():
    from foundation.v3.local_deployment import LocalDeploymentMutations
    identity_obj = identity().model_copy(update={"source_digest": "b" * 64})
    mutations = LocalDeploymentMutations(factory=None, adapter=None, authority=None, control=None, audit=None,
                                         now=None, identifier=None)
    import pytest
    with pytest.raises(PermissionError, match="source changed"):
        mutations._verify_source(identity_obj)


def test_gate_e_constraint_change_denies_dispatch():
    import json
    from hashlib import sha256

    from foundation.v3.local_deployment import LocalDeploymentMutations

    authoritative = {"deployment": None}

    def current_digest(identity_obj):
        return sha256(":".join([
            identity_obj.source_digest, "1", "c1", "d1", "b1", "RECOMMENDED",
            json.dumps(authoritative, sort_keys=True, separators=(",", ":")), "local_process",
        ]).encode()).hexdigest()

    identity_obj = identity().model_copy(update={"engineering_digest": current_digest(identity())})

    def revalidate(identity_obj):
        if current_digest(identity_obj) != identity_obj.engineering_digest:
            raise PermissionError("The reviewed engineering decision changed after approval.")

    mutations = LocalDeploymentMutations(factory=None, adapter=None, authority=None, control=None, audit=None,
                                         now=None, identifier=None, revalidate_engineering=revalidate)
    mutations.revalidate_engineering(identity_obj)

    authoritative["deployment"] = "container-only"
    import pytest
    with pytest.raises(PermissionError, match="engineering decision changed"):
        mutations.revalidate_engineering(identity_obj)


def test_gate_g_operation_specific_health_identity(local_reference_port):
    import time

    adapter = LocalDeploymentAdapter(python_executable=sys.executable)
    identity_obj = identity(port=local_reference_port).model_copy(update={"deployment_id": "a" * 32})
    launched = adapter.launch(identity_obj)

    def poll(expected_marker):
        for _ in range(20):
            try:
                observed = adapter.health(identity_obj)
                if observed["status"] == 200:
                    return observed
            except Exception:
                pass
            time.sleep(0.2)
        raise AssertionError("application did not become healthy")

    observed = poll(identity_obj)
    assert observed["marker"] is True

    wrong_id = identity_obj.model_copy(update={"deployment_id": "c" * 32})
    wrong = adapter.health(wrong_id)
    assert wrong["marker"] is False

    adapter.terminate(launched["pid"], expected_creation=launched["creation"])


@pytest.mark.multiprocess
def test_local_worker_launches_application_and_verifies_health(tmp_path, local_reference_port):
    import json
    import os
    import subprocess

    import httpx
    from fastapi.testclient import TestClient

    import foundation.app as app_module
    from foundation.store import Project

    db_url = f"sqlite:///{tmp_path / 'm61-worker.sqlite3'}"
    app = app_module.create_app(db_url)
    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={"email": "m61-worker@example.test", "password": "fixture-m61-password"}).status_code == 201
        workspace = client.post("/workspaces", json={"name": "M61 Worker"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        root = f"/workspaces/{workspace}"
        project = root + "/projects/lab"
        composed = client.post(project + "/operational/compose",
                               json={"constraints": {}, "port": local_reference_port})
        assert composed.status_code == 200, composed.text
        record = composed.json()
        assert record["status"] == "EXECUTION_READY"
        deployment = record["deployment"]
        assert client.post(project + "/local/deployments/" + deployment["operation_id"] + "/approve",
                           json={"operation_digest": deployment["digest"]}).json()["status"] == "QUEUED"

    env = os.environ.copy()
    repo_root = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "services.cloud_worker", "--provider", "local",
         "--database-url", db_url, "--max-polls", "18", "--interval", "1.0"],
        cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr

    health = httpx.get(f"http://127.0.0.1:{local_reference_port}/health", timeout=5.0, trust_env=False)
    assert health.status_code == 200 and health.json()["service"] == "lab-sample-app"

    verify_app = app_module.create_app(db_url)
    with verify_app.state.database.begin() as db:
        from foundation.store import ConnectorOperation
        row = db.get(ConnectorOperation, deployment["operation_id"])
        receipt = json.loads(row.result_json)
        assert receipt["observed_marker"] is True
        pid = receipt["pid"]
    from foundation.v3.local_deployment import LocalDeploymentAdapter
    adapter = LocalDeploymentAdapter()
    terminated = adapter.terminate(int(pid), expected_creation=receipt.get("creation"))
    assert terminated["terminated"] is True
