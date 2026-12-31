"""Do people send an app the same kind of numbers its model learned from?

The app keeps the numbers it receives in ``/data/inputs.csv``, in its own data volume. Evidently compares them with the
data of the last training, in a container without internet that sees both files read-only and runs only for the check.
"""
import json
import math
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from foundation.execution.data_versions import DataVersions
from foundation.execution.local_app import BUILD_SECONDS, AppRunError
from foundation.execution.model_tracking import _failed, _run

IMAGE = "mercurivops-evidently:1"
FOLDER = Path(__file__).resolve().parents[2] / "deploy" / "evidently"
DAY = 24 * 60 * 60
MISSING = "This app does not save the numbers it receives yet."


def _said(done: subprocess.CompletedProcess) -> dict[str, Any]:
    """Only the expected values are read: the numbers come from whoever used the app."""
    try:
        found = json.loads(done.stdout.strip().splitlines()[-1])
        if found.get("error"):
            return {"state": "NOT_READY", "detail": MISSING if found["error"] == "missing" else str(found["error"])[:200]}
        rows, enough = int(found["rows"]), int(found["enough"])
        columns = [{"name": str(item["name"])[:80], "changed": bool(item["changed"]), "then": float(item["then"]),
                    "now": float(item["now"])} for item in found["columns"][:100]]
        if not all(math.isfinite(item["then"]) and math.isfinite(item["now"]) for item in columns):
            raise ValueError("unusable numbers")
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        raise AppRunError("The check did not give a result.") from None
    if rows < enough:
        return {"state": "NOT_ENOUGH", "detail": f"Not enough data yet: {rows} of at least {enough}.", "rows": rows}
    changed = [f"{item['name']} (average was {item['then']:.4g}, now {item['now']:.4g})" for item in columns if item["changed"]]
    detail = f"The data has changed: {', '.join(changed)}." if changed else "The data looks the same."
    return {"state": "CHANGED" if changed else "SAME", "detail": f"{detail} {rows} new rows compared."[:900], "rows": rows}


class DataDrift:
    def __init__(self, *, run: Callable = _run, clock: Callable[[], float] = time.time):
        self._docker, self._clock = run, clock

    @staticmethod
    def last(store: DataVersions) -> dict[str, Any] | None:
        try:
            return json.loads((store.folder / "drift.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def due(self, store: DataVersions) -> bool:
        """Only after the first check by button, because that one downloads the check's packages."""
        last = self.last(store)
        return bool(last) and self._clock() - last["at"] >= DAY

    def keep(self, store: DataVersions, result: dict[str, Any]) -> dict[str, Any]:
        result["at"] = int(self._clock())
        store.folder.mkdir(parents=True, exist_ok=True)
        (store.folder / "drift.json").write_text(json.dumps(result), encoding="utf-8")
        return result

    def check(self, app: Any, store: DataVersions) -> dict[str, Any]:
        trained = store.trained_on()
        if not trained:
            raise AppRunError("Train the model on your data first, so there is something to compare with.")
        volume = f"{app.name}-data"
        if self._docker(["volume", "inspect", volume], 30.0).returncode != 0:
            result = {"state": "NOT_READY", "detail": MISSING}  # asked first: Docker would make an empty one
        else:
            if self._docker(["image", "inspect", IMAGE], 30.0).returncode != 0:
                built = self._docker(["build", "--tag", IMAGE, str(FOLDER)], BUILD_SECONDS)
                if built.returncode != 0:
                    raise _failed("The check could not be prepared", built)
            name = app.name.replace("-app-", "-drift-")
            self._docker(["rm", "--force", name], 30.0)  # left by a run that was cut off
            try:
                done = self._docker([
                    "run", "--name", name, "--network", "none", "--memory", "700m", "--cpus", "1", "--pids-limit", "128",
                    "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp",
                    "--volume", f"{trained}:/then/data.csv:ro", "--volume", f"{volume}:/now:ro", IMAGE], 300.0)
            finally:
                # The time limit ends only the Docker command, so the container is removed by name.
                self._docker(["rm", "--force", name], 30.0)
            if done.returncode != 0:
                raise _failed("The check did not finish", done)
            result = _said(done)
        return self.keep(store, result)
