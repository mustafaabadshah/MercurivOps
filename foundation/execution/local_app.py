"""Build one merged commit with Docker, run it on this computer or one server, check it, and go back if it fails.

Docker is the record of what is running: names and labels carry the commit, the port and the previous image,
so a restart of MercurivOps loses nothing. The app is published on loopback only, gets no MercurivOps
settings or secrets, only the ones its owner saved for it, and is never called healthy without an HTTP answer from it.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from foundation.execution.app_settings import hide
from foundation.v3.container_engineering import _redact_container_logs

BUILD_SECONDS = 900
HEALTH_SECONDS = 420  # a model library can take minutes to load; a crashed app is noticed at once
HEALTH_PATHS = ("/health", "/")
_NO_REGISTRY = re.compile(r"failed to resolve source metadata|failed to do request|no such host|toomanyrequests|failed to authorize", re.IGNORECASE)
_SECRET_NAME = re.compile(r"PASSWORD|SECRET|TOKEN|_KEY$|_URL$", re.IGNORECASE)  # the database's own password has no label
_PASSED_CHECK = re.compile(r'"GET /(health)? HTTP/[\d.]+" (2\d\d|3\d\d|404)\b')
MEMORY_BYTES = 768 * 1024 ** 2
WORKER = "mercurivops.worker"  # the image label with the command of the project's background worker
WORKER_SECONDS = 10  # a worker that still runs after this long has started
RUN_LIMITS = ("--memory", "768m", "--cpus", "1", "--pids-limit", "256", "--cap-drop", "ALL",
              "--security-opt", "no-new-privileges")


class AppRunError(RuntimeError):
    """A step that failed, in words the owner can act on."""


def write_source(files: dict[str, bytes], root: Path) -> None:
    for name, content in files.items():
        pure = PurePosixPath(name)
        if pure.is_absolute() or ".." in pure.parts or "\\" in name or ":" in name or not pure.parts:
            raise AppRunError(f"The repository has an unsafe file path: {name[:120]}")
        target = root.joinpath(*pure.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def worker_command(files: dict[str, bytes]) -> str:
    """The ``worker:`` line of the project's Procfile, or an empty string."""
    found = re.search(r"^worker:[ \t]*(\S.*?)\s*$", files.get("Procfile", b"").decode("utf-8", "replace"), re.MULTILINE)
    return found[1] if found else ""


def used_bytes(text: str) -> float | None:
    """The first number in Docker's own words, such as ``23.5MiB / 768MiB``."""
    used = re.match(r"\s*([\d.]+)\s*(B|KiB|MiB|GiB)", text)
    return float(used[1]) * 1024 ** ("B", "KiB", "MiB", "GiB").index(used[2]) if used else None


# Apps never share the address of MercurivOps (127.0.0.1): a browser sends a sign-in cookie to every port of an address.
# shortcut: macOS answers only on 127.0.0.1 until 127.0.0.2 is added by hand, add it there when someone uses a Mac.
HOST = "127.0.0.2"


class LocalApp:
    """One project's app. ``key`` is a short hex id, safe in Docker names."""

    host: tuple[str, ...] = ()  # extra Docker arguments that choose the machine
    run_extra: tuple[str, ...] = ()
    publish_on = HOST

    def __init__(self, key: str, *, health_seconds: float = HEALTH_SECONDS):
        self.name = f"mercurivops-app-{key}"
        self.health_seconds = health_seconds
        self.settings: Callable[[], dict[str, str]] = dict  # the owner's keys for this app, read when it starts
        self.worker = f"mercurivops-worker-{key}"
        self.services: Any = None  # AppServices, only where an app may have a database and a worker

    def _docker(self, *args: str, timeout: float = 60.0, check: bool = True,
                env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        exe = shutil.which("docker")
        if not exe:
            raise AppRunError("Docker is not installed on this computer.")
        try:
            done = subprocess.run([exe, *self.host, *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, check=False, env={**os.environ, **env} if env else None)
        except subprocess.TimeoutExpired:
            raise AppRunError(f"Docker did not finish within {int(timeout)} seconds.") from None
        if done.returncode and not self.host and re.search(r"error during connect|cannot connect to the docker daemon|docker api at", done.stderr or "", re.I):
            raise AppRunError("Docker is off. Open Docker Desktop and wait until it says that the engine runs.")
        if check and done.returncode != 0:
            tail = _redact_container_logs((done.stderr or done.stdout)[-1500:])[0]
            raise AppRunError(f"Docker could not {args[0]}: {tail.strip()}")
        return done

    def current(self) -> dict[str, Any] | None:
        """What Docker holds for this app now, or ``None``."""
        found = self._docker("container", "inspect", self.name, check=False)
        if found.returncode != 0:
            if "no such container" in found.stderr.lower():
                return None
            # Not an answer about the app: Docker is off or the server cannot be reached.
            raise AppRunError(f"Docker could not be asked: {_redact_container_logs(found.stderr[-500:])[0].strip()}")
        item = json.loads(found.stdout)[0]
        labels = item["Config"].get("Labels") or {}
        return {"image": item["Config"]["Image"], "running": bool(item["State"].get("Running")),
                "id": str(item.get("Id", ""))[:12], "exit_code": item["State"].get("ExitCode"),
                "out_of_memory": bool(item["State"].get("OOMKilled")),
                "port": int(labels.get("mercurivops.port") or 0), "commit": labels.get("mercurivops.commit", ""),
                "previous": labels.get("mercurivops.previous", ""), "beside": labels.get("mercurivops.beside", ""),
                "managed_by": labels.get("mercurivops.managed_by", "")}

    def _image_label(self, image: str, name: str) -> str:
        found = self._docker("image", "inspect", image, check=False)
        if found.returncode != 0:
            raise AppRunError("That version is no longer on this computer. Run it again from GitHub.")
        return (json.loads(found.stdout)[0]["Config"].get("Labels") or {}).get(name, "")

    def _keeps_data(self, image: str) -> bool:
        """The Dockerfile says ``VOLUME /data``: what the app saves there has to outlive one version."""
        config = json.loads(self._docker("image", "inspect", image).stdout)[0]["Config"]
        return "/data" in (config.get("Volumes") or {})

    def _image_port(self, image: str) -> int:
        item = json.loads(self._docker("image", "inspect", image).stdout)[0]
        ports = sorted(int(port.split("/")[0]) for port in (item["Config"].get("ExposedPorts") or {})
                       if port.endswith("/tcp"))
        if not ports:
            raise AppRunError("The Dockerfile does not say which port the app uses. Add an EXPOSE line.")
        return ports[0]

    def has(self, commit: str) -> bool:
        return self._docker("image", "inspect", f"{self.name}:{commit}", check=False).returncode == 0

    def build(self, files: dict[str, bytes], commit: str, newest: bool = False) -> str:
        """``newest`` takes the newest base image, so its security fixes arrive with each run. The running image is kept to go back to."""
        if "Dockerfile" not in files:
            raise AppRunError("This version has no Dockerfile, so it cannot be run yet.")
        image = f"{self.name}:{commit}"
        if newest and (running := self.current()) and running["commit"] == commit:
            image += f"-{int(time.time())}"
        with tempfile.TemporaryDirectory(prefix="mercurivops-app-") as folder:
            write_source(files, Path(folder))
            worker = worker_command(files)  # kept with the image, so going back also brings back the right worker
            build = ["build", "--tag", image, "--label", f"mercurivops.commit={commit}", *(("--label", f"{WORKER}={worker}") if worker else ())]
            try:
                self._docker(*build, *(("--pull",) if newest else ()), folder, timeout=BUILD_SECONDS)
            except AppRunError as error:
                if not newest or not _NO_REGISTRY.search(str(error)):
                    raise
                self._docker(*build, folder, timeout=BUILD_SECONDS)  # without internet the base that is here still works
        return image

    def refuse_worker(self, commit: str, where: str) -> None:
        """Said before anything starts: without its worker the app would only look complete."""
        if self._image_label(f"{self.name}:{commit}", WORKER):
            raise AppRunError(f"This app has a background worker (its Procfile), and {where} cannot run one yet. "
                              "Use the normal Run button on this computer.")

    def address(self, port: int) -> str:
        return f"http://{self.publish_on}:{port}"

    def new_port(self) -> int:
        return _free_port()

    def trouble(self, port: int) -> str:
        """Why the app fails its health check, or an empty string when it passes."""
        for path in HEALTH_PATHS:
            try:
                status = httpx.get(self.address(port) + path, timeout=3.0, follow_redirects=False,
                                   trust_env=False).status_code
            except httpx.HTTPError:
                return "The app is started but does not answer."
            if status != 404:
                return "" if 200 <= status < 400 else f"The app answers with error {status} on {path}."
        return "The app answers, but has no page at /health or /."

    def healthy(self, port: int) -> bool:
        return not self.trouble(port)

    def failure(self, state: dict[str, Any]) -> str:
        """What is wrong with the container ``current`` described, or an empty string."""
        if state["running"]:
            return self.trouble(state["port"]) or (self.services.trouble(state["beside"]) if self.services else "")
        if state["out_of_memory"]:
            return "The app ran out of memory and stopped."
        return f"The app stopped (exit code {state['exit_code']})."

    def memory(self) -> float | None:
        """Bytes the running app uses now, or ``None`` when Docker does not say."""
        try:
            done = self._docker("stats", "--no-stream", "--format", "{{.MemUsage}}", self.name, check=False,
                                timeout=20.0)
        except AppRunError:
            return None
        return used_bytes(done.stdout) if done.returncode == 0 else None

    def names(self) -> set[str]:
        """Every app container on this machine, stopped ones included. Fails if Docker does not answer."""
        listed = self._docker("container", "ls", "--all", "--filter", "name=mercurivops-app-",
                              "--format", "{{.Names}}")
        return set(listed.stdout.split())

    def wake(self) -> list[str]:
        """Start again what stopped together with Docker: only that ends with 255. What a person stopped is gone or ends otherwise.
        An open web link is never opened again."""
        ended = self._docker("container", "ls", "--all", "--filter", "exited=255", "--filter", "name=mercurivops-",
                             "--format", "{{.Names}}").stdout.split()
        ours = [name for name in ended if re.fullmatch(r"mercurivops-((db|cache|app|worker)-[0-9a-f]{12}|mlflow|prometheus|grafana)", name)]
        for name in sorted(ours, key=lambda name: not name.startswith(("mercurivops-db", "mercurivops-cache"))):  # an app needs its database
            self._docker("start", name, check=False)
        return ours

    def _wait_healthy(self, port: int) -> bool:
        deadline = time.monotonic() + self.health_seconds
        while time.monotonic() < deadline:
            state = self.current()
            if not state or not state["running"]:
                return False
            if self.healthy(port):
                return True
            time.sleep(1.0)
        return False

    def _given(self, image: str, settings: dict[str, str]) -> list[str]:
        """What the app and its worker both get: the owner's keys, the kept folder and the way to the database."""
        # Docker gets the names here and takes the values from its own environment, so no value is ever part of a
        # command line, a file, an image or an error message.
        given = [part for name in sorted(settings) for part in ("--env", name)]
        if given:
            given += ["--label", f"mercurivops.settings={','.join(sorted(settings))}"]
        if self._keeps_data(image):  # outside the container, so an update or going back keeps it
            given += ["--volume", f"{self.name}-data:/data"]
        if self.services and self.services.hosts(settings):
            given += ["--network", "bridge", "--network", self.services.network]
        return given

    def _start(self, image: str, port: int, previous: str) -> None:
        commit = self._image_label(image, "mercurivops.commit")
        settings = self.settings()
        given = self._given(image, settings)
        if self.services:
            worker = ["worker"] if self._image_label(image, WORKER) else []
            if beside := [*self.services.hosts(settings), *worker]:
                given += ["--label", f"mercurivops.beside={','.join(beside)}"]
            self._docker("rm", "--force", self.worker, check=False)
        self._docker("rm", "--force", self.name, check=False)
        self._docker(
            "run", "--detach", "--name", self.name, *RUN_LIMITS, *self.run_extra,
            "--publish", f"{self.publish_on}:{port}:{self._image_port(image)}",
            "--label", f"mercurivops.port={port}", "--label", f"mercurivops.commit={commit}",
            "--label", f"mercurivops.previous={previous}", *given, image,
            **({"env": settings} if settings else {}),
        )

    def _start_worker(self, image: str) -> str:
        """Run the project's worker beside the app, from the same version. Why it does not run, or an empty string."""
        command = self._image_label(image, WORKER) if self.services else ""
        if not command:
            return ""
        settings = self.settings()
        self._docker("run", "--detach", "--name", self.worker, *RUN_LIMITS, "--no-healthcheck", *self._given(image, settings),
                     "--entrypoint", "sh", image, "-c", command, **({"env": settings} if settings else {}))
        for _ in range(WORKER_SECONDS):
            time.sleep(1.0)
            if wrong := self.services.trouble("worker"):
                return f"{wrong} {self._log_tail(self.worker)}"
        return ""

    def deploy(self, image: str, check: Callable[[int], str] | None = None) -> dict[str, Any]:
        """Start ``image`` in place of the current one; keep the current one if the new one fails its check.

        ``check`` says what else is wrong with a healthy app. Then the version before comes back, if there is one.
        """
        before = self.current()
        port = before["port"] if before and before["port"] else self.new_port()
        self._image_port(image)  # refuse before touching the running app
        if before:
            replaced = before["image"] != image
            previous = before["image"] if replaced else before["previous"]
        else:
            previous = ""
        if self.services:  # also before touching it: a database that does not start leaves the app as it is
            settings = self.settings()
            self.services.start(settings)
            # When nothing runs, the version before is not known. A database without any backup is a new one.
            if "db" in self.services.hosts(settings) and (before["image"] != image if before else self.services.backups()):
                self.services.backup()
        failed = "did not answer its health check"
        try:
            self._start(image, port, previous)
            ok = self._wait_healthy(port)
            why = "" if ok else self._log_tail()
            if ok and (why := self._start_worker(image)):
                ok, failed = False, "started, but its background worker did not"
        except AppRunError as error:
            ok, why = False, str(error)
        wrong = check(port) if ok and check else ""
        if wrong and before and before["image"] != image:
            ok, why, failed = False, wrong, "did not pass its test questions"
        if ok:
            self._forget_old_versions(image, previous)
            return {"state": "HEALTHY", "port": port, "detail": wrong}
        self._docker("rm", "--force", self.name, check=False)
        if self.services:
            self._docker("rm", "--force", self.worker, check=False)
        if not before or before["image"] == image:
            return {"state": "FAILED", "port": port, "detail": f"The app {failed}. {why}".strip()}
        self._start(before["image"], port, before["previous"])
        if self._wait_healthy(port):
            self._start_worker(before["image"])  # when it does not run, the watcher says so
            return {"state": "ROLLED_BACK", "port": port, "detail":
                    f"The new version {failed}, so the previous one is running again. {why}".strip()}
        return {"state": "FAILED", "port": port,
                "detail": "The new version failed, and the previous one did not come back healthy."}

    def _forget_old_versions(self, *keep: str) -> None:
        """Every version builds an image. Only the running one and the one to go back to are needed."""
        try:
            listed = self._docker("image", "ls", self.name, "--format", "{{.Repository}}:{{.Tag}}", check=False)
            for image in set(listed.stdout.split()) - set(keep):
                if image.startswith(f"{self.name}:"):
                    self._docker("image", "rm", image, check=False)
        except AppRunError:
            pass  # tidying up never turns a working run into a failed one

    def logs(self, name: str = "") -> str:
        """The last lines the app, or the worker with this name, printed, with secrets removed."""
        done = self._docker("logs", "--tail", "400", name or self.name, check=False)
        # Redact before cutting, so a secret cut in half cannot slip through.
        text = hide(done.stdout + done.stderr, self._given_settings(name or self.name))
        text = _redact_container_logs(text, max_bytes=64_000)[0]
        # The health checks would push the app's real output out of the last lines.
        return "\n".join([line for line in text.splitlines() if not _PASSED_CHECK.search(line)][-15:]).strip()[-1200:]

    def log_lines(self, name: str = "", lines: int = 300) -> list[dict[str, str]]:
        """The newest lines with their time, oldest first and with secrets removed, for the owner to read."""
        done = self._docker("logs", "--timestamps", "--tail", str(lines * 3), name or self.name, check=False)
        if done.returncode != 0:
            return []
        text = _redact_container_logs(hide(done.stdout + done.stderr, self._given_settings(name or self.name)), max_bytes=2_000_000)[0]
        # Docker gives what was printed and the errors apart; the time puts them back in order.
        parts = sorted((line.partition(" ") for line in text.splitlines() if not _PASSED_CHECK.search(line)), key=lambda part: part[0])
        return [{"at": at, "text": said[:2000]} for at, _, said in parts if said.strip()][-lines:]

    def _given_settings(self, container: str) -> dict[str, str]:
        """The values this container really started with, so a key replaced since then is hidden too."""
        found = self._docker("container", "inspect", container, check=False)
        if found.returncode != 0:
            return {}
        config = json.loads(found.stdout)[0]["Config"]
        names = (config.get("Labels") or {}).get("mercurivops.settings", "").split(",")
        given = dict(item.split("=", 1) for item in config.get("Env") or [] if "=" in item)
        return {name: value for name, value in given.items() if name in names or _SECRET_NAME.search(name)}

    def _log_tail(self, name: str = "") -> str:
        text = self.logs(name)
        return f"Last lines from the app: {text}" if text else "The app printed nothing."

    def pause(self) -> None:
        """Stop the app and its worker for a moment. ``deploy`` with the same version starts them again."""
        self._docker("stop", self.name)
        self._docker("rm", "--force", self.worker, check=False)

    def stop(self) -> None:
        self._docker("rm", "--force", self.name, check=False)
        if self.services:  # what the database holds stays on this computer
            self._docker("rm", "--force", self.worker, check=False)
            self.services.stop()


class ServerApp(LocalApp):
    """The same app on the owner's one server, reached by SSH with a key kept on this computer.

    The server's web proxy sends the public address to ``PORT``, so a server holds one app. Health is checked
    through the public address, as a visitor would.
    """

    PORT = 18080
    run_extra = ("--restart", "unless-stopped")  # back after a server restart
    publish_on = "127.0.0.1"  # where the server's web proxy looks; MercurivOps does not run there

    def __init__(self, key: str, *, docker_host: str, url: str, health_seconds: float = 120):
        super().__init__(key, health_seconds=health_seconds)
        self.host = ("--host", docker_host)
        self.url = url.rstrip("/")

    def address(self, port: int) -> str:
        return self.url

    def new_port(self) -> int:
        if self.names() - {self.name}:
            raise AppRunError("This server already runs another project's app. Stop that one first.")
        return self.PORT


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]
