"""Run one project's app through Terraform, from a fixed file that only MercurivOps fills in.

A plan is saved to a file and the owner approves that exact file; only it is applied. Afterwards Terraform is asked
again, and the work counts as done only when it answers that nothing is left to change and the app itself answers.
Each project's files and Terraform state stay in MercurivOps's data folder on this computer.
"""
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from foundation.execution.app_server import folder
from foundation.execution.local_app import AppRunError, LocalApp
from foundation.v3.iac_engineering import redact_iac_output

TEMPLATE = Path(__file__).resolve().parents[2] / "deploy" / "terraform-app"
RESOURCE = "docker_container.app"
CHANGES = {("no-op",): "none", ("create",): "create", ("update",): "update", ("delete",): "delete",
           ("delete", "create"): "replace", ("create", "delete"): "replace"}
# Terraform gets only what Windows and Docker need, so no MercurivOps setting or key can reach it.
_PASSED = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP", "HOME", "USERPROFILE", "PATHEXT", "COMSPEC")


def _run(command: list[str], cwd: Path, env: dict[str, str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise AppRunError(f"Terraform did not finish within {int(timeout)} seconds.") from None


def program() -> str | None:
    found = shutil.which("terraform")
    own = Path.home() / "tools" / "terraform" / ("terraform.exe" if os.name == "nt" else "terraform")
    return found or (str(own) if own.is_file() else None)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TerraformApp:
    """``app`` is the same app the Run button controls, so both name, measure and check one container."""

    def __init__(self, key: str, app: LocalApp, *, run: Callable = _run, tool: Callable[[], str | None] = program,
                 root: Path | None = None):
        self.app, self._run, self._tool = app, run, tool
        self._root = root or folder() / "terraform"
        self.folder = self._root / key

    def _terraform(self, *args: str, timeout: float = 180.0, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess:
        exe = self._tool()
        if not exe:
            raise AppRunError("Terraform is not installed on this computer.")
        plugins = self._root / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        settings = self._root / "settings.tfrc"  # empty: the owner's own Terraform settings must not change a plan
        settings.touch()
        env = {name: os.environ[name] for name in _PASSED if name in os.environ}
        env |= {"TF_IN_AUTOMATION": "1", "TF_INPUT": "0", "CHECKPOINT_DISABLE": "1",
                "TF_PLUGIN_CACHE_DIR": str(plugins), "TF_CLI_CONFIG_FILE": str(settings)}
        done = self._run([exe, *args], self.folder, env, timeout)
        if done.returncode not in ok:
            said = redact_iac_output((done.stderr or done.stdout)[-1500:])[0].strip()
            raise AppRunError(f"Terraform could not {args[0]}: {said}")
        return done

    def version(self) -> str:
        """Terraform's version, or an empty string when it is not installed."""
        if not self._tool():
            return ""
        self.folder.mkdir(parents=True, exist_ok=True)
        return str(json.loads(self._terraform("version", "-json", timeout=30).stdout)["terraform_version"])

    def _docker_host(self) -> str:
        said = self.app._docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}").stdout.strip()
        if not said.startswith(("npipe://", "unix://")):
            raise AppRunError("Terraform runs apps only with Docker on this computer.")
        return said

    def digest(self) -> str:
        """The exact Terraform files and values a plan was made from."""
        return _sha(b"\0".join((self.folder / name).read_bytes()
                               for name in ("main.tf", ".terraform.lock.hcl", "terraform.tfvars.json")))

    def lock_digest(self) -> str:
        return _sha((self.folder / ".terraform.lock.hcl").read_bytes())

    def serial(self) -> int:
        try:
            return int(json.loads((self.folder / "terraform.tfstate").read_text(encoding="utf-8"))["serial"])
        except FileNotFoundError:
            return 0

    def _write(self, commit: str, before: dict[str, Any] | None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        for name in ("main.tf", ".terraform.lock.hcl"):
            shutil.copyfile(TEMPLATE / name, self.folder / name)
        image = f"{self.app.name}:{commit}"
        values = {"docker_host": self._docker_host(), "app_name": self.app.name, "app_commit": commit,
                  "keeps_data": self.app._keeps_data(image),
                  "app_port": before["port"] if before and before["port"] else self.app.new_port(),
                  "inside_port": self.app._image_port(image)}
        (self.folder / "terraform.tfvars.json").write_text(json.dumps(values, indent=2), encoding="utf-8")

    def plan(self, commit: str, *, remove: bool = False) -> dict[str, Any]:
        """Save a plan and say what it would do. Nothing that runs is touched."""
        before = self.app.current()
        if not remove:
            self._write(commit, before)
        elif not (self.folder / "terraform.tfvars.json").is_file():
            raise AppRunError("Terraform does not run this app.")
        self._terraform("init", "-no-color", timeout=600)
        self._terraform("validate", "-no-color")
        file = self.folder / "plan.bin"
        file.unlink(missing_ok=True)
        stopped = before and not before["running"] and before["managed_by"] == "terraform"
        extra = ["-destroy"] if remove else [f"-replace={RESOURCE}"] if stopped else []
        self._terraform("plan", "-no-color", f"-out={file.name}", *extra)
        shown = json.loads(self._terraform("show", "-json", file.name).stdout)
        action = "none"
        for item in shown.get("resource_changes") or []:
            if item.get("mode") == "data":
                continue
            change = CHANGES.get(tuple(item["change"]["actions"]))
            if item["address"] != RESOURCE or change is None:
                raise AppRunError(f"The plan would change something unexpected ({item['address']}), so it was refused.")
            action = change
        values = json.loads((self.folder / "terraform.tfvars.json").read_text(encoding="utf-8"))
        return {"sha256": _sha(file.read_bytes()), "config": self.digest(), "lock": self.lock_digest(),
                "serial": self.serial(), "action": action, "remove": remove, "commit": values["app_commit"],
                "port": values["app_port"], "container": before["id"] if before else "",
                # The Run button's container has the same name, so it has to go first.
                "takes_over": bool(before and before["managed_by"] != "terraform" and not remove)}

    def apply(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Apply the approved file, then check the result with Terraform and with the app itself."""
        file = self.folder / "plan.bin"
        if not file.is_file() or _sha(file.read_bytes()) != plan["sha256"] or self.digest() != plan["config"]:
            raise AppRunError("The plan changed after it was shown. Make a new plan.")
        before = self.app.current()
        if (before["id"] if before else "") != plan["container"]:
            raise AppRunError("The app changed after the plan was made. Make a new plan.")
        try:
            if plan["takes_over"]:
                self.app.stop()
            self._terraform("apply", "-no-color", file.name, timeout=300)
            if plan["remove"]:
                if self.app.current():
                    raise AppRunError("Terraform finished, but the app is still there.")
                return {"state": "REMOVED", "detail": "Terraform removed the app. The Run button can start it again."}
            # Terraform's Docker plugin has no setting for this limit of the Run button.
            self.app._docker("update", "--pids-limit", "256", self.app.name)
            if not self.app._wait_healthy(plan["port"]):
                raise AppRunError(f"The app did not answer its health check. {self.app._log_tail()}")
        except AppRunError as error:
            return {"state": "FAILED", "detail": f"{error} {self._bring_back(before)}".strip()}
        finally:
            file.unlink(missing_ok=True)  # one approval, one use
        left = self._terraform("plan", "-no-color", "-detailed-exitcode", "-lock=false", ok=(0, 2))
        self.app._forget_old_versions(f"{self.app.name}:{plan['commit']}")
        if left.returncode:
            return {"state": "UNCONFIRMED", "detail": "The app answers, but Terraform still sees something to change."}
        return {"state": "HEALTHY", "detail": "Checked again: Terraform finds no changes, and the app answers."}

    def _bring_back(self, before: dict[str, Any] | None) -> str:
        """A version that worked before is started again, by the Run button's way, so the app is not left down."""
        if not before or not before["commit"] or not before["running"]:
            return ""
        now = self.app.current()
        if now and now["id"] == before["id"] and now["running"]:
            return "The version that was running still runs."
        try:
            self.app._start(f"{self.app.name}:{before['commit']}", before["port"], "")
            if self.app._wait_healthy(before["port"]):
                return "The previous version is running again, without Terraform."
        except AppRunError:
            pass
        return "The previous version did not come back."
