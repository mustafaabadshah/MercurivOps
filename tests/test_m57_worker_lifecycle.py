import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from foundation import app as app_module
from foundation.store import ConnectorOperation, Project
from foundation.v3.cloud_governance import CloudResource
from services import cloud_worker

ACCOUNT = "123456789012"
INSTANCE = "i-0123456789abcdef0"
ARN = f"arn:aws:ec2:us-east-1:{ACCOUNT}:instance/{INSTANCE}"


def test_worker_main_fails_closed_without_database():
    assert cloud_worker.main(["--authority-module", "some.module"]) == 2


def test_worker_main_fails_closed_without_authority():
    assert cloud_worker.main(["--database-url", "sqlite:///nope.sqlite3"]) == 2


def test_worker_main_fails_closed_on_missing_authority_module(tmp_path):
    code = cloud_worker.main([
        "--database-url", f"sqlite:///{tmp_path / 'x.sqlite3'}",
        "--authority-module", "mercurivops_no_such_module_xyz",
    ])
    assert code == 2


def test_load_cloud_authority_rejects_missing_factory():
    with pytest.raises(ValueError):
        cloud_worker.load_cloud_authority("services.local_agent.agent")


AUTHORITY_MODULE = '''
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from foundation.v3.aws_engineering import AwsReadAdapter
from foundation.v3.cloud_governance import CloudOwnership, ProductionCloudAuthority, ReviewedStopPrice
from foundation.v3.pricing_intelligence import PricingObservation

ACCOUNT = "__ACCOUNT__"
INSTANCE = "__INSTANCE__"
ARN = "__ARN__"
STATE_FILE = Path("__STATE_FILE__")
OBSERVED_AT = __OBSERVED_AT__
ROLE_NAME = "ReadOnly"


def _read():
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def _write(state):
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


class AccessDenied(Exception):
    def __init__(self):
        super().__init__("Controlled trust probe denied.")
        self.response = {"Error": {"Code": "AccessDenied"}}


class _Sts:
    def __init__(self):
        self.arn = None

    def assume_role(self, **params):
        if params.get("RoleSessionName") == "mercurivops-trust-check":
            raise AccessDenied()
        self.arn = f"arn:aws:sts::{ACCOUNT}:assumed-role/{ROLE_NAME}/{params['RoleSessionName']}"
        return {"AssumedRoleUser": {"Arn": self.arn}, "Credentials": {
            "AccessKeyId": "controlled-id", "SecretAccessKey": "controlled-secret",
            "SessionToken": "controlled-token", "Expiration": datetime.now(UTC) + timedelta(minutes=15),
        }}

    def get_caller_identity(self):
        return {"Arn": self.arn, "Account": ACCOUNT}

    def describe_instances(self, *, InstanceIds):
        assert InstanceIds == [INSTANCE]
        return {"Reservations": [{"OwnerId": ACCOUNT, "Instances": [{
            "InstanceId": INSTANCE, "InstanceType": "t3.micro", "State": {"Name": _read()["state"]},
        }]}]}

    def stop_instances(self, **arguments):
        assert arguments["InstanceIds"] == [INSTANCE] and arguments["Force"] is False
        state = _read()
        state["stop_calls"] = state.get("stop_calls", 0) + 1
        state["state"] = "stopped"
        _write(state)
        return {"StoppingInstances": [{"InstanceId": INSTANCE, "CurrentState": {"Name": "stopping"}}]}


STS = _Sts()


def _client_factory(service, region, credentials):
    assert service in {"sts", "ec2"} and region == "us-east-1"
    return STS


def build_cloud_authority():
    adapter = AwsReadAdapter(STS, _client_factory)

    def ownership(resource):
        return CloudOwnership(
            resource=resource, classification="MERCURIVOPS_NATIVE_MANAGED",
            source_id="reviewed-test-inventory", source_revision="management-evidence-1",
            decision_actor_id="fixture-reviewer", revision=1,
            observed_at=OBSERVED_AT, valid_until=OBSERVED_AT + 1800, designated_non_production=True,
        )

    def price(resource):
        return ReviewedStopPrice(
            resource=resource, incremental_upper_bound=Decimal("0.10"), horizon_hours=2,
            assumptions="Synthetic independent reviewer bound for dispatch-related costs.",
            observation=PricingObservation(
                observation_id="reviewed-fixture-only", provider="aws", product="ec2.compute", sku="t3.micro",
                region="us-east-1", rate="0.50", billing_unit="hour", freshness_state="FRESH",
                retrieved_at=datetime.fromtimestamp(OBSERVED_AT, UTC).isoformat(),
                source_url="https://example.test/approved-fixture-price", source_hash="reviewed-price-test-digest",
            ),
        )

    return adapter, ProductionCloudAuthority(
        worker_id="provider-worker", reviewed_ownership=ownership, pricing=price,
        iac_targets=lambda *_: (ARN,),
    )
'''


def test_worker_lifecycle_launches_consumes_and_exits(tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text(json.dumps({"state": "running"}), encoding="utf-8")
    observed_at = app_module.now()

    content = (AUTHORITY_MODULE
               .replace("__ACCOUNT__", ACCOUNT)
               .replace("__INSTANCE__", INSTANCE)
               .replace("__ARN__", ARN)
               .replace("__STATE_FILE__", str(state_file).replace("\\", "\\\\"))
               .replace("__OBSERVED_AT__", str(observed_at)))
    (tmp_path / "authority_mod.py").write_text(content, encoding="utf-8")

    sys.path.insert(0, str(tmp_path))
    try:
        authority_mod = __import__("authority_mod")
        adapter, authority = authority_mod.build_cloud_authority()
    finally:
        sys.path.pop(0)

    db_url = f"sqlite:///{tmp_path / 'worker.sqlite3'}"
    app = app_module.create_app(db_url, aws_read_adapter=adapter, production_cloud=authority)

    with TestClient(app, headers={"Origin": app_module.ORIGIN}) as client:
        assert client.post("/auth/register", json={
            "email": "worker@example.test", "password": "fixture-password-m57",
        }).status_code == 201
        workspace = client.post("/workspaces", json={"name": "Worker lab"}).json()["id"]
        with app.state.database.begin() as db:
            db.add(Project(id="lab", workspace_id=workspace, name="Lab", created_at=1, updated_at=1))
        root = f"/workspaces/{workspace}"
        project = root + "/projects/lab"
        connection = client.post(project + "/aws/connections", json={
            "display_name": "Worker lab", "account_id": ACCOUNT,
            "role_arn": f"arn:aws:iam::{ACCOUNT}:role/ReadOnly", "region": "us-east-1",
        }).json()
        connection_id = connection["connection_id"]
        connection_url = project + "/aws/connections/" + connection_id
        assert client.post(connection_url + "/verify").status_code == 200
        resource = CloudResource(
            workspace_id=workspace, project_id="lab", connection_id=connection_id, account_id=ACCOUNT,
            region="us-east-1", resource_id=INSTANCE, canonical_id=ARN,
        )
        assert len(app.state.provision_reviewed_cloud_grants(resource, connection["owner_id"])) == 2
        target = {"resource_id": INSTANCE}
        assert client.post(connection_url + "/management-registration", json=target).status_code == 200
        prepared = client.post(connection_url + "/stop", json={
            **target, "maximum_incremental_usd": "0.10", "horizon_hours": 2,
        })
        assert prepared.status_code == 200, prepared.text
        proposal = prepared.json()
        operation_id = proposal["operation_id"]
        approved = client.post(project + "/aws/stop/" + operation_id + "/approve",
                               json={"operation_digest": proposal["digest"]})
        assert approved.json()["status"] == "QUEUED"
        assert json.loads(state_file.read_text(encoding="utf-8"))["state"] == "running"

    env = os.environ.copy()
    env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
    repo_root = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [sys.executable, "-m", "services.cloud_worker",
         "--database-url", db_url, "--authority-module", "authority_mod",
         "--max-polls", "3", "--interval", "0.2"],
        cwd=str(repo_root), env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr

    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["state"] == "stopped"
    assert state["stop_calls"] == 1

    verify_app = app_module.create_app(db_url)
    with verify_app.state.database.begin() as db:
        row = db.get(ConnectorOperation, operation_id)
        receipt = json.loads(row.result_json)
        assert receipt["observed_state"] == "stopped"
        assert receipt["attribution"] == "ACCEPTED_REQUEST_AND_STATE_OBSERVED"
