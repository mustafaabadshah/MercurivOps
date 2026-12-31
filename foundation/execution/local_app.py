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
_PASSED_CHECK = re.compile(r'"GET /(health)? HTTP/[\d.]+" (2\d\d|3\d\d|404)\b')
MEMORY_BYTES = 768 * 1024 ** 2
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
                "previous": labels.get("mercurivops.previous", ""),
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

    def build(self, files: dict[str, bytes], commit: str) -> str:
        if "Dockerfile" not in files:
            raise AppRunError("This version has no Dockerfile, so it cannot be run yet.")
        image = f"{self.name}:{commit}"
        with tempfile.TemporaryDirectory(prefix="mercurivops-app-") as folder:
            write_source(files, Path(folder))
            self._docker("build", "--tag", image, "--label", f"mercurivops.commit={commit}", folder,
                         timeout=BUILD_SECONDS)
        return image

    def address(self, port: int) -> str:
        return f"http://{HOST}:{port}"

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
            return self.trouble(state["port"])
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
        used = re.match(r"\s*([\d.]+)\s*(B|KiB|MiB|GiB)", done.stdout if done.returncode == 0 else "")
        return float(used[1]) * 1024 ** ("B", "KiB", "MiB", "GiB").index(used[2]) if used else None

    def names(self) -> set[str]:
        """Every app container on this machine, stopped ones included. Fails if Docker does not answer."""
        listed = self._docker("container", "ls", "--all", "--filter", "name=mercurivops-app-",
                              "--format", "{{.Names}}")
        return set(listed.stdout.split())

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

    def _start(self, image: str, port: int, previous: str) -> None:
        commit = self._image_label(image, "mercurivops.commit")
        settings = self.settings()
        # Docker gets the names here and takes the values from its own environment, so no value is ever part of a
        # command line, a file, an image or an error message.
        given = [part for name in sorted(settings) for part in ("--env", name)]
        if given:
            given += ["--label", f"mercurivops.settings={','.join(sorted(settings))}"]
        if self._keeps_data(image):  # outside the container, so an update or going back keeps it
            given += ["--volume", f"{self.name}-data:/data"]
        self._docker("rm", "--force", self.name, check=False)
        self._docker(
            "run", "--detach", "--name", self.name, *RUN_LIMITS, *self.run_extra,
            "--publish", f"{self.publish_on}:{port}:{self._image_port(image)}",
            "--label", f"mercurivops.port={port}", "--label", f"mercurivops.commit={commit}",
            "--label", f"mercurivops.previous={previous}", *given, image,
            **({"env": settings} if settings else {}),
        )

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
        try:
            self._start(image, port, previous)
            ok = self._wait_healthy(port)
            why = "" if ok else self._log_tail()
        except AppRunError as error:
            ok, why = False, str(error)
        failed = "did not answer its health check"
        wrong = check(port) if ok and check else ""
        if wrong and before and before["image"] != image:
            ok, why, failed = False, wrong, "did not pass its test questions"
        if ok:
            self._forget_old_versions(image, previous)
            return {"state": "HEALTHY", "port": port, "detail": wrong}
        self._docker("rm", "--force", self.name, check=False)
        if not before or before["image"] == image:
            return {"state": "FAILED", "port": port, "detail": f"The app did not answer its health check. {why}".strip()}
        self._start(before["image"], port, before["previous"])
        if self._wait_healthy(port):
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

    def logs(self) -> str:
        """The last lines the app printed, with secrets removed."""
        done = self._docker("logs", "--tail", "400", self.name, check=False)
        # Redact before cutting, so a secret cut in half cannot slip through.
        text = hide(done.stdout + done.stderr, self._given_settings())
        text = _redact_container_logs(text, max_bytes=64_000)[0]
        # The health checks would push the app's real output out of the last lines.
        return "\n".join([line for line in text.splitlines() if not _PASSED_CHECK.search(line)][-15:]).strip()[-1200:]

    def _given_settings(self) -> dict[str, str]:
        """The values this container really started with, so a key replaced since then is hidden too."""
        found = self._docker("container", "inspect", self.name, check=False)
        if found.returncode != 0:
            return {}
        config = json.loads(found.stdout)[0]["Config"]
        names = (config.get("Labels") or {}).get("mercurivops.settings", "").split(",")
        given = dict(item.split("=", 1) for item in config.get("Env") or [] if "=" in item)
        return {name: given[name] for name in names if name in given}

    def _log_tail(self) -> str:
        text = self.logs()
        return f"Last lines from the app: {text}" if text else "The app printed nothing."

    def stop(self) -> None:
        self._docker("rm", "--force", self.name, check=False)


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
