"""The plan is shown first, one approval installs it, and a failed version does not replace the running one."""
import json
from subprocess import CompletedProcess

import pytest

from foundation.execution.kubernetes_app import CLUSTER, KubernetesApp
from foundation.execution.local_app import AppRunError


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
