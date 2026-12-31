"""MLflow control. Docker and MLflow are stand-ins here; live runs are recorded in the change description."""
import subprocess

import httpx
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution.model_tracking import ModelTracking
from foundation.store import AuditEvent


class Fake:
    def __init__(self):
        self.state, self.commands = "absent", []

    def run(self, arguments, timeout):
        self.commands.append(arguments)
        verb = arguments[0]
        if verb == "container":
            if self.state == "absent":
                return subprocess.CompletedProcess(arguments, 1, "", "Error: No such container: mercurivops-mlflow")
            return subprocess.CompletedProcess(arguments, 0, "true" if self.state == "running" else "false", "")
        self.state = {"run": "running", "start": "running", "stop": "stopped"}.get(verb, self.state)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    def fetch(self, method, url, **request):
        if url.endswith("/health"):
            body = {}
        elif url.endswith("experiments/search"):
            body = {"experiments": [{"experiment_id": "1", "name": "example"}]}
        elif url.endswith("runs/search"):
            body = {"runs": [{"info": {"run_id": "r1", "run_name": "first", "experiment_id": "1", "status": "FINISHED"},
                              "data": {"metrics": [{"key": "accuracy", "value": 0.973684}]}}]}
        else:
            body = {"registered_models": [{"name": "iris", "latest_versions": [{"version": "2"}]}]}
        return httpx.Response(200, json=body, request=httpx.Request(method, url))


def test_a_server_on_the_old_address_moves_once_and_keeps_its_records():
    fake, address = Fake(), ["127.0.0.1"]
    fake.state = "running"

    def run(arguments, timeout):
        done = fake.run(arguments, timeout)
        if arguments[0] == "rm":
            fake.state = "absent"
        elif arguments[0] == "run":
            address[0] = arguments[arguments.index("--publish") + 1].split(":")[0]
        elif done.returncode == 0 and arguments[0] == "container":
            done.stdout += f" {address[0]}\n"
        return done

    tracking = ModelTracking(run=run, fetch=fake.fetch, wait=lambda seconds: None)
    tracking.start()
    tracking.start()
    assert [command for command in fake.commands if command[0] == "rm"] == [["rm", "--force", "mercurivops-mlflow"]]
    assert address == ["127.0.0.2"] and not any(command[0] == "volume" for command in fake.commands)


def test_start_publishes_on_loopback_only_and_stop_keeps_the_records(world):  # noqa: F811
    fake = Fake()
    world.app.state.model_tracking.__init__(run=fake.run, fetch=fake.fetch, wait=lambda seconds: None)
    url = f"/api/v1/workspaces/{world.wid}/projects/p/model-tracking"

    assert world.client.get(url).json()["state"] == "NOT_RUNNING"
    assert world.client.post(url + "/example").status_code == 409
    view = world.client.post(url + "/start").json()
    assert view["state"] == "RUNNING"
    assert view["runs"][0]["metrics"] == {"accuracy": 0.9737}
    assert view["models"] == [{"name": "iris", "version": 2}]
    [started] = [command for command in fake.commands if command[0] == "run"]
    assert started[started.index("--publish") + 1] == "127.0.0.2:5000:5000"
    assert started[started.index("--pull") + 1] == "never"
    assert "mercurivops-mlflow:/mlflow" in started

    assert world.client.post(url + "/stop").json()["state"] == "NOT_RUNNING"
    assert not any(command[0] in {"rm", "volume"} for command in fake.commands)
    with world.app.state.database() as db:
        actions = [row.action for row in db.query(AuditEvent).filter(AuditEvent.target == "mercurivops-mlflow")]
    assert "model_tracking.start.approve" in actions and "model_tracking.stop.result" in actions


def test_docker_that_does_not_answer_is_said_so():
    def down(arguments, timeout):
        return subprocess.CompletedProcess(arguments, 1, "", "error during connect: daemon is not running")

    view = ModelTracking(run=down).status()
    assert view["state"] == "UNAVAILABLE" and "daemon is not running" in view["detail"]


class RunningApp:
    def current(self):
        return {"running": True, "port": 53000, "commit": "c" * 40}

    def address(self, port):
        return f"http://127.0.0.1:{port}"


def test_records_the_running_model_once_for_each_commit(world):  # noqa: F811
    versions, described = [], {"name": "iris", "accuracy": 0.973684}

    def fetch(method, url, **request):
        path, body = url.split("/mlflow/")[-1], {}
        if url == "http://127.0.0.1:53000/model":
            body = described
        elif path == "model-versions/search":
            body = {"model_versions": versions}
        elif path == "experiments/create":
            body = {"experiment_id": "7"}
        elif path == "runs/create":
            body = {"run": {"info": {"run_id": "r1", "artifact_uri": "mlflow-artifacts:/7/r1/artifacts"}}}
        elif path == "model-versions/create":
            versions.append({"version": "1", "tags": request["json"]["tags"]})
            body = {"model_version": {"version": "1"}}
        return httpx.Response(200, json=body, request=httpx.Request(method, url))

    fake = Fake()
    fake.state = "running"
    world.app.state.model_tracking.__init__(run=fake.run, fetch=fetch, app_factory=lambda key: RunningApp())
    url = f"/api/v1/workspaces/{world.wid}/projects/p/model-tracking/record"

    assert world.client.post(url).json() == {"name": "iris", "version": 1, "accuracy": 0.9737, "already": False}
    assert world.client.post(url).json()["already"] is True
    assert len(versions) == 1
    described["name"] = "iris' OR '1'='1"
    assert "does not describe a model" in world.client.post(url).json()["detail"]


def test_a_chatbots_new_answers_become_numbers_once_and_never_text():
    rows = [{"id": 6, "at": 1000, "ok": 1, "seconds": 2.5, "tokens_in": 12, "tokens_out": 5, "text": "private"},
            {"id": 7, "at": 1001, "ok": 0, "seconds": 0, "tokens_in": 0, "tokens_out": 0}]
    sent, asked = [], []

    def fetch(method, url, **request):
        if url.endswith("/numbers"):
            asked.append(request["params"]["after"])
            body = {"answers": rows}
        elif url.endswith("experiments/search"):
            body = {"experiments": [{"experiment_id": "4", "name": "mercurivops-chatbots"}]}
        elif url.endswith("runs/search"):
            body = {"runs": [{"info": {"run_id": "r1"}, "data": {
                "metrics": [{"key": "seconds", "value": 1, "step": "6"}],
                "tags": [{"key": "mercurivops.commit", "value": "c" * 40}]}}]}
        elif url.endswith("/health"):
            body = {}
        else:
            sent.append((url, request.get("json")))
            body = {}
        return httpx.Response(200, json=body, request=httpx.Request(method, url))

    assert ModelTracking(fetch=fetch).record_answers("bot", "p", "c" * 40, "http://127.0.0.1:53000/") == 1
    [(traces, spans), (url, body)] = sent
    [span] = spans["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert traces.endswith("/v1/traces") and span["status"] == {"code": 2} and len(span["traceId"]) == 32
    assert asked == [6] and url.endswith("runs/log-batch") and body["run_id"] == "r1"
    assert {(item["key"], item["value"], item["step"]) for item in body["metrics"]} == {
        ("seconds", 0.0, 7), ("tokens_in", 0.0, 7), ("tokens_out", 0.0, 7), ("failed", 1.0, 7)}
    assert "private" not in str(sent)
