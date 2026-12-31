"""DVC versions of one project's data, and training on a chosen version.

The data stays in a folder next to MercurivOps, never on GitHub. DVC runs here only to store and restore data
files; training runs inside a limited Docker container with no network. What goes to GitHub is a normal change
proposal: the version's pointer, the saved model and its score.
"""
import csv
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from foundation.execution.local_app import RUN_LIMITS, AppRunError, LocalApp, write_source
from foundation.v3.container_engineering import _redact_container_logs

TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / "dvc-app"
DATA = "data/data.csv"
POINTER = DATA + ".dvc"
MAX_BYTES = 50 * 1024 ** 2
TRAIN_SECONDS = 600
_NUMBER = re.compile(r"\s*[-+]?[\d.,]+(e[-+]?\d+)?\s*", re.IGNORECASE)
_MD5 = re.compile(r"\bmd5:\s*([0-9a-f]{32})\b")


def data_root() -> Path:
    set_to = os.getenv("MERCURIVOPS_DATA_DIR")
    return Path(set_to) if set_to else TEMPLATE.parents[2] / "mercurivops-data"


def column_stats(text: str) -> dict[str, list[float]]:
    """Mean and spread of each number column; the last column is the answer and is left out."""
    rows = [row for row in csv.reader(text.splitlines()) if row]
    found = {}
    for index, name in enumerate(rows[0][:-1] if rows else []):
        try:
            values = [float(row[index]) for row in rows[1:]]
        except (ValueError, IndexError):
            continue
        if values and all(math.isfinite(value) for value in values):
            found[name] = [statistics.fmean(values), statistics.pstdev(values)]
    return found


def drifted(then: dict[str, list[float]], now: dict[str, list[float]]) -> list[str]:
    """Columns whose average moved by more than half of their old spread, or that are new or gone."""
    notes = [f"{name}: gone from the data" for name in then if name not in now]
    notes += [f"{name}: a new column" for name in now if name not in then]
    for name, (mean, spread) in then.items():
        if name in now and abs(now[name][0] - mean) > max(spread / 2, abs(mean) * 1e-6, 1e-9):
            notes.append(f"{name}: average was {mean:.4g}, now {now[name][0]:.4g}")
    return notes


def program() -> str | None:
    found = shutil.which("dvc")
    own = Path.home() / "tools" / "dvc" / ("Scripts/dvc.exe" if os.name == "nt" else "bin/dvc")
    return found or (str(own) if own.is_file() else None)


def _run(command: list[str], cwd: Path) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180, check=False,
                              env={**{k: v for k, v in os.environ.items() if not k.startswith("MERCURIVOPS")},
                                   "DVC_NO_ANALYTICS": "1"})
    except subprocess.TimeoutExpired:
        raise AppRunError("DVC did not finish within 3 minutes.") from None



def _first_line(path: Path) -> str:
    with path.open(encoding="utf-8", errors="replace") as file:
        return file.readline()


class DataVersions:
    def __init__(self, key: str, *, run: Callable = _run, tool: Callable[[], str | None] = program,
                 root: Path | None = None):
        self.folder = (root or data_root()) / key
        self._run, self._tool = run, tool
        self.data = self.folder / DATA

    def _dvc(self, *args: str) -> None:
        exe = self._tool()
        if not exe:
            raise AppRunError("DVC is not installed on this computer.")
        done = self._run([exe, *args], self.folder)
        if done.returncode != 0:
            said = _redact_container_logs((done.stderr or done.stdout)[-800:])[0].strip()
            raise AppRunError(f"DVC could not {args[0]}: {said}")

    def history(self) -> list[dict[str, Any]]:
        try:
            return json.loads((self.folder / "versions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def stats(self) -> dict[str, list[float]]:
        if not self.data.is_file() or self.data.stat().st_size > MAX_BYTES:
            return {}
        return column_stats(self.data.read_text(encoding="utf-8", errors="replace"))

    def summary(self) -> str:
        """The training data in one line for the chat: its columns, size and place. The rows stay on this computer."""
        try:
            if self.data.stat().st_size > MAX_BYTES:
                return ""
            with self.data.open(encoding="utf-8", errors="replace") as file:
                first = file.readline()
                names = next(csv.reader([first]), [])
                rows = sum(1 for line in file if line.strip())
            if not names:
                return ""
            # A first line that no training has used as column names may be a row with someone's data in it.
            trained = self.trained_on()
            named = trained and trained != self.data and _first_line(trained) == first
        except (OSError, csv.Error):
            return ""
        place = f"The file is on this computer: {self.data}"
        if not named or any(_NUMBER.fullmatch(cell) for cell in names):
            return f"{rows + 1} lines in {len(names)} columns. The column names are known after the first training on it. {place}"
        said = ", ".join(name.strip()[:40] for name in names[:30])
        return f"{rows} rows with the columns {said} (the last one is the answer). {place}"

    def trained_on(self) -> Path | None:
        """The exact file of the last training. The current file is used only when DVC no longer has it."""
        history = self.history()
        if not history:
            return None
        md5 = history[-1]["md5"]
        kept = self.folder / ".dvc" / "cache" / "files" / "md5" / md5[:2] / md5[2:]
        return kept if kept.is_file() else self.data if self.data.is_file() else None

    def prepare(self) -> None:
        """Make the data folder, so the owner has a place to put the file."""
        self.data.parent.mkdir(parents=True, exist_ok=True)

    def check(self) -> None:
        if not self.data.is_file():
            raise AppRunError(f"Put your data in this file first: {self.data}")
        if self.data.stat().st_size > MAX_BYTES:
            raise AppRunError("The data file is larger than 50 MB.")

    def track(self) -> dict[str, str]:
        """Store the current data as a DVC version and return its pointer."""
        self.check()
        if not (self.folder / ".dvc").is_dir():
            self._dvc("init", "--no-scm")
        self._dvc("add", DATA)
        pointer = (self.folder / POINTER).read_text(encoding="utf-8")
        found = _MD5.search(pointer)
        if not found:
            raise AppRunError("DVC did not say which version it stored.")
        return {"pointer": pointer, "md5": found[1]}

    def remember(self, version: dict[str, Any]) -> None:
        kept = [item for item in self.history() if item["md5"] != version["md5"]]
        kept.append({**version, "at": int(time.time())})
        (self.folder / "versions.json").write_text(json.dumps(kept[-20:], indent=2), encoding="utf-8")

    def restore(self, md5: str) -> None:
        """Put an earlier data version back. The current data is stored first, so it is never lost."""
        chosen = next((item for item in self.history() if item["md5"] == md5), None)
        if not chosen:
            raise AppRunError("That data version is not on this computer.")
        if self.data.is_file():
            self.track()
        (self.folder / POINTER).write_text(chosen["pointer"], encoding="utf-8")
        self._dvc("checkout", "--force", POINTER)

    def train(self, app: LocalApp, image: str) -> dict[str, Any]:
        """Train on the current data inside ``image``, which has the project's libraries."""
        with tempfile.TemporaryDirectory(prefix="mercurivops-train-") as folder:
            write_source({"train.py": (TEMPLATE / "train.py").read_bytes(), DATA: self.data.read_bytes()}, Path(folder))
            name = app.name.replace("-app-", "-train-")
            app._docker("rm", "--force", name, check=False)  # left by a run that was cut off
            try:
                done = app._docker("run", "--name", name, "--network", "none", *RUN_LIMITS, "--volume", f"{folder}:/work:ro",
                                   "--workdir", "/work", image, "python", "train.py", "--print",
                                   check=False, timeout=TRAIN_SECONDS)
            finally:
                # The time limit ends only the Docker command, so the container is removed by name.
                app._docker("rm", "--force", name, check=False)
        if done.returncode != 0:
            said = _redact_container_logs(done.stderr[-800:])[0].strip()
            raise AppRunError("Training failed. The data needs a header row, number columns and the answer "
                              f"in the last column. {said}")
        try:
            result = json.loads(done.stdout.strip().splitlines()[-1])
            float(result["metrics"]["accuracy"])
            result["model"]["coef"]
        except (ValueError, IndexError, KeyError, TypeError):
            raise AppRunError("Training did not report a model.") from None
        return result


def proposed_files(files: dict[str, bytes], pointer: str, result: dict[str, Any]) -> dict[str, str]:
    """The text files the pull request adds or changes; files already as wanted are left out."""
    model = files.get("model.py", b"").decode("utf-8", errors="replace")
    if "def train(" not in model:
        raise AppRunError("This works for an app whose model.py has a train() function. This one does not.")
    ignored = files.get(".gitignore", b"").decode("utf-8", errors="replace")
    wanted = {name: (TEMPLATE / name).read_text(encoding="utf-8") for name in ("train.py", "model.py", "dvc.yaml")}
    wanted |= {
        POINTER: pointer,
        "model.json": json.dumps(result["model"], indent=2) + "\n",
        "metrics.json": json.dumps(result["metrics"], indent=2) + "\n",
    }
    if "/data/data.csv" not in ignored.splitlines():
        wanted[".gitignore"] = ignored + ("\n" if ignored and not ignored.endswith("\n") else "") + "/data/data.csv\n"
    return {name: text for name, text in wanted.items()
            if files.get(name, b"").decode("utf-8", errors="replace").replace("\r\n", "\n") != text.replace("\r\n", "\n")}
