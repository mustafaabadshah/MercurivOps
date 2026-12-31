"""Run one app on a small Kubernetes on this computer, installed with Helm.

The cluster is one k3s container and Helm runs from its own container, so nothing is installed on the computer.
The chart is MercurivOps's fixed template, never one read from the repository. One app runs there at a time.
"""
import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from foundation.execution.local_app import HOST, AppRunError, LocalApp
from foundation.v3.kubernetes_files import kubernetes_files

CLUSTER = "mercurivops-k8s"
K3S = "rancher/k3s:v1.31.5-k3s1"
HELM = "alpine/helm:3.16.4"
RELEASE = "app"
NODE_PORT = 30080
HOST_PORT = 18080


class KubernetesApp:
    def __init__(self, app: LocalApp):
        self.app = app

    def _docker(self, *args: str, **options):
        return self.app._docker(*args, **options)

    def _inside(self, *args: str, timeout: float = 60.0, check: bool = True):
        return self._docker("exec", CLUSTER, *args, timeout=timeout, check=check)

    def cluster_running(self) -> bool:
        found = self._docker("container", "inspect", "--format", "{{.State.Running}}", CLUSTER, check=False)
        return found.returncode == 0 and found.stdout.strip() == "true"

    def missing(self) -> str:
        """The tool image that is not downloaded, or nothing. MercurivOps never downloads it by itself."""
        for image in (K3S, HELM):
            if self._docker("image", "inspect", image, check=False).returncode != 0:
                return image
        return ""

    def _start_cluster(self) -> None:
        # A cluster stopped by a restart of this computer is started again, which keeps its versions.
        if not self.cluster_running() and self._docker("start", CLUSTER, check=False).returncode != 0:
            self._docker("rm", "--force", CLUSTER, check=False)
            self._docker("run", "--detach", "--privileged", "--name", CLUSTER, "--memory", "1500m",
                         "--publish", f"{HOST}:{HOST_PORT}:{NODE_PORT}", K3S, "server",
                         "--disable=traefik", "--disable=metrics-server", timeout=120)
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            ready = self._inside("kubectl", "get", "nodes", "--no-headers", check=False)
            if ready.returncode == 0 and " Ready " in ready.stdout:
                return
            time.sleep(3)
        raise AppRunError("Kubernetes did not become ready in 4 minutes. This computer may be short of memory.")

    def _helm(self, folder: Path | None, *args: str, timeout: float = 120.0, check: bool = True):
        """Helm in a container: joined to the cluster's network, or with no network when only rendering."""
        if folder is None:
            raise AppRunError("Helm needs a working folder.")
        network = f"container:{CLUSTER}" if (folder / "kubeconfig").is_file() else "none"
        return self._docker("run", "--rm", "--network", network, "--volume", f"{folder}:/work",
                            "--env", "KUBECONFIG=/work/kubeconfig", HELM, *args, timeout=timeout, check=check)

    def _connect(self, folder: Path) -> None:
        config = self._inside("cat", "/etc/rancher/k3s/k3s.yaml").stdout
        (folder / "kubeconfig").write_text(config, encoding="utf-8")

    def _chart(self, folder: Path, repository: str, port: int, commit: str) -> str:
        files = kubernetes_files(repository, "main", f"EXPOSE {port}")
        for path, text in files.items():
            if not path.startswith("deploy/helm/"):
                continue
            target = folder / "chart" / Path(*Path(path).parts[3:])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        values = (f"replicaCount: 1\nimage:\n  repository: {self.app.name}\n  tag: \"{commit}\"\n"
                  f"service:\n  port: {port}\n  type: NodePort\n  nodePort: {NODE_PORT}\n"
                  "resources:\n  requests:\n    memory: 128Mi\n  limits:\n    memory: 768Mi\n    cpu: \"1\"\n")
        (folder / "values.yaml").write_text(values, encoding="utf-8")
        return values

    def revisions(self) -> list[dict[str, Any]]:
        """What Helm has installed, oldest first. Empty when the cluster or the app is not there."""
        if not self.cluster_running():
            return []
        with tempfile.TemporaryDirectory(prefix="mercurivops-helm-") as name:
            folder = Path(name)
            self._connect(folder)
            done = self._helm(folder, "history", RELEASE, "--output", "json", check=False)
        try:
            return json.loads(done.stdout) if done.returncode == 0 else []
        except ValueError:
            return []

    def plan(self, repository: str, commit: str) -> dict[str, Any]:
        """Render what Helm would install. Nothing is started."""
        port = self.app._image_port(f"{self.app.name}:{commit}")
        with tempfile.TemporaryDirectory(prefix="mercurivops-helm-") as name:
            folder = Path(name)
            values = self._chart(folder, repository, port, commit)
            shown = self._helm(folder, "template", RELEASE, "/work/chart", "--values", "/work/values.yaml").stdout
        kinds = [line.split(":", 1)[1].strip() for line in shown.splitlines() if line.startswith("kind:")]
        history = self.revisions()
        # A stopped cluster cannot say what is installed, so that is recorded as unknown, not as nothing.
        revision = (history[-1]["revision"] if history else 0) if self.cluster_running() else None
        return {"commit": commit, "repository": repository, "port": port, "resources": kinds,
                "upgrade": bool(history), "revision": revision,
                "digest": hashlib.sha256(f"{commit}\n{values}\n{shown}".encode()).hexdigest()}

    def apply(self, plan: dict[str, Any]) -> dict[str, str]:
        self._start_cluster()
        history = self.revisions()
        if plan["revision"] is not None and (history[-1]["revision"] if history else 0) != plan["revision"]:
            raise AppRunError("The cluster changed after the plan was made. Make a new plan.")
        with tempfile.TemporaryDirectory(prefix="mercurivops-helm-") as name:
            folder = Path(name)
            self._chart(folder, plan["repository"], plan["port"], plan["commit"])
            self._docker("save", "--output", str(folder / "image.tar"), f"{self.app.name}:{plan['commit']}",
                         timeout=600)
            self._docker("cp", str(folder / "image.tar"), f"{CLUSTER}:/tmp/image.tar", timeout=600)
            (folder / "image.tar").unlink(missing_ok=True)
            self._inside("ctr", "-n", "k8s.io", "images", "import", "/tmp/image.tar", timeout=600)
            self._inside("rm", "-f", "/tmp/image.tar")
            self._connect(folder)
            # --atomic puts the earlier release back when the new one does not become ready.
            done = self._helm(folder, "upgrade", "--install", RELEASE, "/work/chart", "--values",
                              "/work/values.yaml", "--atomic", "--wait", "--timeout", "7m", timeout=600, check=False)
        if done.returncode != 0:
            return {"state": "FAILED", "detail": "The new version did not become ready, so Helm kept what ran "
                                                 f"before. {done.stderr[-400:].strip()}"}
        return self._checked(plan["commit"])

    def _checked(self, commit: str) -> dict[str, str]:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.app.healthy(HOST_PORT):
                return {"state": "HEALTHY", "detail": f"Version {commit[:7]} runs on Kubernetes and answers."}
            time.sleep(3)
        return {"state": "UNCONFIRMED", "detail": "Kubernetes says it is ready, but the app did not answer."}

    def rollback(self) -> dict[str, str]:
        if len(self.revisions()) < 2:
            raise AppRunError("There is no earlier version on the cluster.")
        with tempfile.TemporaryDirectory(prefix="mercurivops-helm-") as name:
            folder = Path(name)
            self._connect(folder)
            self._helm(folder, "rollback", RELEASE, "--wait", "--timeout", "7m", timeout=600)
        return self._checked(self.running_commit())

    def remove(self) -> dict[str, str]:
        """Remove the cluster and everything in it, which also frees its memory."""
        if not shutil.which("docker"):
            raise AppRunError("Docker is not installed on this computer.")
        self._docker("rm", "--force", "--volumes", CLUSTER, timeout=120)
        return {"state": "REMOVED", "detail": "Kubernetes and the app on it are removed."}

    def running_commit(self) -> str:
        """The version in the cluster, read from the image its deployment uses."""
        found = self._inside("kubectl", "get", "deployments", "--output",
                             "jsonpath={.items[0].spec.template.spec.containers[0].image}", check=False)
        tag = found.stdout.strip().rpartition(":")[2] if found.returncode == 0 else ""
        return tag if len(tag) == 40 else ""

    def status(self) -> dict[str, Any]:
        running = self.cluster_running()
        history = self.revisions() if running else []
        live = bool(history) and self.app.healthy(HOST_PORT)
        return {"cluster": running, "revision": history[-1]["revision"] if history else 0,
                "commit": self.running_commit() if live else "",
                "url": self.app.address(HOST_PORT) if live else "", "can_go_back": len(history) > 1,
                "missing": self.missing()}
