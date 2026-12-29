"""MLflow on this computer: start it, stop it and read what was recorded.

One server for the installation, published on loopback only, with its records in a Docker volume so they
survive a stop or a restart. It gets no MercurivOps settings or secrets. MLflow has no sign-in of its own.
"""
import math
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from typing import Any

import httpx

from foundation.execution.local_app import AppRunError, LocalApp
from foundation.v3.container_engineering import _redact_container_logs

NAME = "mercurivops-mlflow"
IMAGE = "ghcr.io/mlflow/mlflow:latest"
URL = "http://127.0.0.1:5000"
SHOWN = 10
APPS_EXPERIMENT = "mercurivops-apps"

# Trains a tiny model on a built-in example data set, to show that recording and versions work.
EXAMPLE = """
import mlflow, mlflow.sklearn
from sklearn.datasets import load_iris
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import train_test_split
mlflow.set_tracking_uri("http://127.0.0.1:5000")
mlflow.set_experiment("mercurivops-example")
x, x_test, y, y_test = train_test_split(*load_iris(return_X_y=True), random_state=0)
with mlflow.start_run(run_name="example-iris"):
    model = LogisticRegression(max_iter=200).fit(x, y)
    mlflow.log_param("max_iter", 200)
    mlflow.log_metric("accuracy", model.score(x_test, y_test))
    mlflow.sklearn.log_model(model, name="model", registered_model_name="example-iris",
                             serialization_format="skops", pip_requirements=["scikit-learn"])
"""


def _run(arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
    exe = shutil.which("docker")
    if not exe:
        raise AppRunError("Docker is not installed on this computer.")
    try:
        return subprocess.run([exe, *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise AppRunError(f"Docker did not finish within {int(timeout)} seconds.") from None


def _failed(what: str, done: subprocess.CompletedProcess) -> AppRunError:
    tail = _redact_container_logs((done.stderr or done.stdout)[-800:])[0].strip()
    return AppRunError(f"{what}: {tail}")


class ModelTracking:
    def __init__(self, *, run: Callable = _run, fetch: Callable = httpx.request,
                 wait: Callable[[float], None] = time.sleep, app_factory: Callable = LocalApp):
        self._docker, self._fetch, self._wait, self.app_factory = run, fetch, wait, app_factory

    def _container(self) -> str:
        """``running``, ``stopped`` or ``absent``. Fails when Docker does not answer."""
        found = self._docker(["container", "inspect", NAME, "--format", "{{.State.Running}}"], 30.0)
        if found.returncode == 0:
            return "running" if found.stdout.strip() == "true" else "stopped"
        if "no such container" in found.stderr.lower():
            return "absent"
        raise _failed("Docker could not be asked", found)

    def _answers(self) -> bool:
        try:
            return self._fetch("GET", f"{URL}/health", timeout=3.0, trust_env=False).status_code == 200
        except httpx.HTTPError:
            return False

    def _read(self, method: str, path: str, **request: Any) -> dict[str, Any]:
        try:
            answer = self._fetch(method, f"{URL}/api/2.0/mlflow/{path}", timeout=10.0, trust_env=False, **request)
            answer.raise_for_status()
            return answer.json()
        except (httpx.HTTPError, ValueError):
            raise AppRunError("MLflow did not answer. Try again in a moment.") from None

    def start(self) -> None:
        state = self._container()
        if state == "stopped":
            done = self._docker(["start", NAME], 60.0)
        elif state == "absent":
            done = self._docker([
                "run", "--detach", "--name", NAME, "--pull", "never", "--memory", "900m", "--cpus", "1",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--publish", "127.0.0.1:5000:5000",
                "--volume", "mercurivops-mlflow:/mlflow", "--env", "MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false",
                IMAGE, "mlflow", "server", "--host", "0.0.0.0", "--port", "5000", "--workers", "1",
                "--backend-store-uri", "sqlite:////mlflow/mlflow.db",
                "--artifacts-destination", "/mlflow/artifacts", "--serve-artifacts"], 120.0)
        else:
            done = None
        if done is not None and done.returncode != 0:
            raise _failed("MLflow could not be started", done)
        for _ in range(90):
            if self._answers():
                return
            if self._container() != "running":
                raise AppRunError("MLflow stopped while starting. It may not have had enough memory.")
            self._wait(2.0)
        raise AppRunError("MLflow is started but does not answer yet. Look again in a minute.")

    def stop(self) -> None:
        if self._container() == "running":
            done = self._docker(["stop", NAME], 60.0)
            if done.returncode != 0:
                raise _failed("MLflow could not be stopped", done)

    def example(self) -> None:
        if self._container() != "running":
            raise AppRunError("Start MLflow first.")
        done = self._docker(["exec", NAME, "python3", "-c", EXAMPLE], 300.0)
        if done.returncode != 0:
            raise _failed("The example did not finish", done)

    def _described_model(self, app_url: str) -> tuple[str, float]:
        """What the running app says about its model. The app is not trusted: only these two values are read."""
        try:
            answer = self._fetch("GET", app_url + "model", timeout=5.0, trust_env=False)
            answer.raise_for_status()
            if len(answer.content) > 10_000:
                raise ValueError("too large")
            said = answer.json()
            name, accuracy = said["name"], float(said["accuracy"])
            if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", name)) or not math.isfinite(accuracy):
                raise ValueError("unusable values")
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise AppRunError("This app does not describe a model. It needs a /model page that gives "
                              "a name and an accuracy.") from None
        return name, round(accuracy, 4)

    def record(self, app_url: str, commit: str) -> dict[str, Any]:
        """Save the running model's name and accuracy as a new version tied to its code. One per commit."""
        if self._container() != "running":
            raise AppRunError("Start MLflow first.")
        name, accuracy = self._described_model(app_url)
        done = self._read("GET", "model-versions/search", params={"filter": f"name='{name}'", "max_results": 100})
        for item in done.get("model_versions", []):
            if any(tag["key"] == "mercurivops.commit" and tag["value"] == commit for tag in item.get("tags", [])):
                return {"name": name, "version": int(item["version"]), "accuracy": accuracy, "already": True}
        experiments = self._read("POST", "experiments/search", json={"max_results": 100}).get("experiments", [])
        experiment = next((item["experiment_id"] for item in experiments if item["name"] == APPS_EXPERIMENT), None)
        if experiment is None:
            experiment = self._read("POST", "experiments/create", json={"name": APPS_EXPERIMENT})["experiment_id"]
        now = int(time.time() * 1000)
        tags = [{"key": "mercurivops.commit", "value": commit}]
        run = self._read("POST", "runs/create", json={
            "experiment_id": experiment, "run_name": f"{name}-{commit[:7]}", "start_time": now, "tags": tags})["run"]
        run_id = run["info"]["run_id"]
        self._read("POST", "runs/log-parameter", json={"run_id": run_id, "key": "commit", "value": commit})
        self._read("POST", "runs/log-metric", json={"run_id": run_id, "key": "accuracy", "value": accuracy,
                                                    "timestamp": now})
        self._read("POST", "runs/update", json={"run_id": run_id, "status": "FINISHED", "end_time": now})
        if not any(item["name"] == name for item in self._read(
                "GET", "registered-models/search", params={"max_results": 100}).get("registered_models", [])):
            self._read("POST", "registered-models/create", json={"name": name})
        version = self._read("POST", "model-versions/create", json={
            "name": name, "source": run["info"]["artifact_uri"], "run_id": run_id, "tags": tags,
            "description": "Recorded from the running app. The model itself stays inside the app."})
        return {"name": name, "version": int(version["model_version"]["version"]), "accuracy": accuracy,
                "already": False}

    def record_training(self, accuracy: float, commit: str, data_version: str) -> str:
        """One run per training, tied to the code and the data it used. Returns the run's name."""
        if self._container() != "running":
            raise AppRunError("Start MLflow first.")
        experiments = self._read("POST", "experiments/search", json={"max_results": 100}).get("experiments", [])
        experiment = next((item["experiment_id"] for item in experiments if item["name"] == APPS_EXPERIMENT), None)
        if experiment is None:
            experiment = self._read("POST", "experiments/create", json={"name": APPS_EXPERIMENT})["experiment_id"]
        now, name = int(time.time() * 1000), f"data-{data_version[:8]}-{commit[:7]}"
        run_id = self._read("POST", "runs/create", json={
            "experiment_id": experiment, "run_name": name, "start_time": now,
            "tags": [{"key": "mercurivops.commit", "value": commit}]})["run"]["info"]["run_id"]
        for key, value in (("commit", commit), ("data_version", data_version)):
            self._read("POST", "runs/log-parameter", json={"run_id": run_id, "key": key, "value": value})
        self._read("POST", "runs/log-metric", json={"run_id": run_id, "key": "accuracy", "value": accuracy,
                                                    "timestamp": now})
        self._read("POST", "runs/update", json={"run_id": run_id, "status": "FINISHED", "end_time": now})
        return name

    def status(self) -> dict[str, Any]:
        view: dict[str, Any] = {"state": "NOT_RUNNING", "url": "", "detail": "", "runs": [], "models": []}
        try:
            state = self._container()
        except AppRunError as error:
            return {**view, "state": "UNAVAILABLE", "detail": str(error)}
        if state != "running":
            return view
        if not self._answers():
            return {**view, "state": "STARTING"}
        try:
            experiments = {item["experiment_id"]: item["name"] for item in self._read(
                "POST", "experiments/search", json={"max_results": 100}).get("experiments", [])}
            runs = self._read("POST", "runs/search", json={
                "experiment_ids": list(experiments), "max_results": SHOWN,
                "order_by": ["attributes.start_time DESC"]}).get("runs", []) if experiments else []
            models = self._read("GET", "registered-models/search", params={"max_results": SHOWN}).get(
                "registered_models", [])
        except AppRunError as error:
            return {**view, "state": "STARTING", "detail": str(error)}
        return {
            **view, "state": "RUNNING", "url": URL + "/",
            "runs": [{
                "id": run["info"]["run_id"], "name": run["info"].get("run_name", ""),
                "experiment": experiments.get(run["info"]["experiment_id"], ""), "status": run["info"].get("status", ""),
                "metrics": {item["key"]: round(float(item["value"]), 4) for item in run["data"].get("metrics", [])[:4]},
            } for run in runs],
            "models": [{"name": model["name"], "version": max(
                (int(item["version"]) for item in model.get("latest_versions", [])), default=0)} for model in models],
        }
