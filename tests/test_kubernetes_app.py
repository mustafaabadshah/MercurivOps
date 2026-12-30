"""The plan is shown first, one approval installs it, and a failed version does not replace the running one."""
import json
from subprocess import CompletedProcess

import pytest

from foundation.execution.kubernetes_app import CLUSTER, KubernetesApp
from foundation.execution.local_app import AppRunError
from foundation.routes.kubernetes_app import current


class Docker:
    """Answers like Docker would, and remembers what was asked."""

    name = "mercurivops-app-abc"

    def __init__(self, upgrade_fails=False):
        self.calls, self.history, self.upgrade_fails = [], [], upgrade_fails

    def _image_port(self, image):
        return 8080

    def healthy(self, port):
        return True

    def address(self, port):
        return f"http://127.0.0.1:{port}"

    def _docker(self, *args, timeout=60.0, check=True):
        self.calls.append(args)
        out, code = "", 0
        if args[:2] == ("container", "inspect"):
            out = "true"
        elif "template" in args:
            out = "kind: Service\n---\nkind: Deployment\n"
        elif "history" in args:
            out, code = json.dumps(self.history), 0 if self.history else 1
        elif "upgrade" in args:
            code = int(self.upgrade_fails)
        elif "deployments" in args:
            out = f"{self.name}:{'a' * 40}"
        elif "get" in args:
            out = "node Ready control-plane"
        return CompletedProcess(args, code, out, "timed out")


def test_plan_then_apply_installs_the_exact_image():
    docker = Docker()
    tool = KubernetesApp(docker)
    plan = tool.plan("owner/app", "a" * 40)
    assert plan["resources"] == ["Service", "Deployment"] and not plan["upgrade"]
    assert not [call for call in docker.calls if "upgrade" in call]
    assert tool.apply(plan)["state"] == "HEALTHY"
    [upgrade] = [call for call in docker.calls if "upgrade" in call]
    assert "--atomic" in upgrade and f"container:{CLUSTER}" in upgrade
    assert any(call[0] == "save" and call[-1] == f"{docker.name}:{'a' * 40}" for call in docker.calls)


def test_a_version_that_does_not_become_ready_is_reported_and_an_old_plan_is_refused():
    docker = Docker(upgrade_fails=True)
    tool = KubernetesApp(docker)
    plan = tool.plan("owner/app", "b" * 40)
    assert tool.apply(plan)["state"] == "FAILED"
    docker.history = [{"revision": 3}]
    with pytest.raises(AppRunError, match="new plan"):
        tool.apply(plan)


def test_a_stopped_cluster_is_started_again_so_its_versions_are_kept():
    docker = Docker()
    answer = docker._docker
    docker._docker = lambda *args, **options: (CompletedProcess(args, 0, "false", "")
                                               if args[:2] == ("container", "inspect") else answer(*args, **options))
    KubernetesApp(docker)._start_cluster()
    assert ("start", CLUSTER) in docker.calls and not [call for call in docker.calls if call[0] in ("run", "rm")]


def test_a_plan_made_while_the_cluster_is_stopped_can_still_be_applied():
    docker = Docker()
    docker.history = [{"revision": 1}]
    answer, stopped = docker._docker, [True]

    def fake(*args, **options):
        if args[:2] == ("container", "inspect"):
            return CompletedProcess(args, 0, "false" if stopped[0] else "true", "")
        if args[:1] == ("start",):
            stopped[0] = False
        return answer(*args, **options)

    docker._docker = fake
    tool = KubernetesApp(docker)
    plan = tool.plan("owner/app", "c" * 40)
    assert plan["revision"] is None
    assert tool.apply(plan)["state"] == "HEALTHY"


def test_a_saved_healthy_result_is_not_repeated_once_the_app_stops_answering():
    healthy = {"state": "HEALTHY", "detail": "Runs and answers."}
    assert current(healthy, "http://127.0.0.1:18080") == healthy
    assert current(healthy, "")["state"] == "STOPPED"
    assert current({"state": "FAILED", "detail": "x"}, "")["state"] == "FAILED"


def test_status_names_the_version_that_runs_in_the_cluster():
    docker = Docker()
    docker.history = [{"revision": 1}]
    docker.missing = lambda: ""
    assert KubernetesApp(docker).status()["commit"] == "a" * 40


def test_going_back_is_healthy_only_when_the_earlier_version_answers(monkeypatch):
    docker = Docker()
    docker.history = [{"revision": 1}, {"revision": 2}]
    assert KubernetesApp(docker).rollback() == {
        "state": "HEALTHY", "detail": f"Version {'a' * 7} runs on Kubernetes and answers."}
    docker.healthy = lambda port: False
    ticks = iter(range(0, 1000, 100))
    monkeypatch.setattr("foundation.execution.kubernetes_app.time.monotonic", lambda: next(ticks))
    monkeypatch.setattr("foundation.execution.kubernetes_app.time.sleep", lambda _: None)
    assert KubernetesApp(docker).rollback()["state"] == "UNCONFIRMED"
