"""The Postgres and Redis of one project's app, in Docker on this computer.

Each project has its own, on a network without internet that only its app and its worker join. Nothing is published.
The address with its password is saved with the project's other settings, encrypted, and is the record that the app has
one: a container that went away is made again around its data. Only ``delete`` removes data.
"""
import re
import secrets
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from foundation.execution.app_settings import CODE, TESTS
from foundation.execution.local_app import AppRunError, used_bytes
from foundation.private_folder import backup_folder, home

READY_SECONDS = 90
BACKUP_SECONDS = 600
KEEP = 7
DAY = 24 * 3600
NEEDED_MEMORY = 300 * 1024 ** 2
_COMMON = ("--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--log-opt", "max-size=5m", "--log-opt", "max-file=2")
_BACKUP = "/tmp/mercurivops.dump"


class Service(NamedTuple):
    title: str
    host: str  # its name on the app's network
    image: str
    address: str  # what the app gets, with {} for the password
    secret: str  # the setting its image reads the password from
    folder: str  # where it keeps its data
    limits: tuple[str, ...]
    command: tuple[str, ...]
    ready: tuple[str, ...]  # succeeds inside the container once it answers


SERVICES = {
    "DATABASE_URL": Service(
        "Postgres", "db", "postgres:17.7-alpine", "postgresql://app:{}@db:5432/app", "POSTGRES_PASSWORD",
        "/var/lib/postgresql/data",
        ("--user", "postgres", "--memory", "256m", "--cpus", "1", "--pids-limit", "128", "--shm-size", "64m"), (),
        # Asked over TCP: while it sets itself up for the first time it answers only on its own socket.
        ("pg_isready", "-q", "-h", "127.0.0.1", "-U", "postgres")),
    "REDIS_URL": Service(
        "Redis", "cache", "redis:7-alpine", "redis://:{}@cache:6379/0", "REDIS_PASSWORD", "/data",
        ("--user", "redis", "--memory", "96m", "--cpus", "0.5", "--pids-limit", "64"),
        ("sh", "-c", 'exec redis-server --requirepass "$REDIS_PASSWORD" --appendonly yes --maxmemory 64mb '
                     "--maxmemory-policy noeviction"),
        ("redis-cli", "ping")),
}
TITLES = {**{service.host: service.title for service in SERVICES.values()}, "worker": "The background worker"}


def needed(files: dict[str, bytes]) -> list[str]:
    """Which of the two the app's own code asks for, also when it can do without."""
    found = set()
    for path, content in files.items():
        if PurePosixPath(path).suffix in CODE and not TESTS.search(path) and len(content) <= 1_000_000:
            text = content.decode("utf-8", errors="ignore")
            found |= {name for name in SERVICES if re.search(rf"""["']{name}["']|process\.env\.{name}\b""", text)}
    return [name for name in SERVICES if name in found]


def owned(settings: dict[str, str]) -> dict[str, str]:
    """The ones MercurivOps made for this app, each with its password. An address the owner typed is not among them."""
    found = {}
    for name, service in SERVICES.items():
        start, end = service.address.split("{}")
        password = settings.get(name, "").removeprefix(start).removesuffix(end)
        if re.fullmatch(r"[0-9a-f]{48}", password) and settings[name] == service.address.format(password):
            found[name] = password
    return found


def new_address(name: str) -> str:
    return SERVICES[name].address.format(secrets.token_hex(24))


def free_memory() -> int | None:
    """Bytes of memory this computer has free. Only Windows is asked; elsewhere nothing is refused."""
    try:
        import win32api
    except ImportError:
        return None
    return win32api.GlobalMemoryStatusEx()["AvailPhys"]


class AppServices:
    """``key`` is the app's own short id, ``docker`` the app's way to call Docker."""

    def __init__(self, key: str, docker: Callable[..., Any]):
        self.key, self.docker = key, docker
        self.network = f"mercurivops-net-{key}"

    def _name(self, host: str) -> str:
        return f"mercurivops-{host}-{self.key}"

    def hosts(self, settings: dict[str, str]) -> list[str]:
        return [SERVICES[name].host for name in owned(settings)]

    def start(self, settings: dict[str, str]) -> None:
        """Everything the app needs beside it, running and answering. What runs already is left alone."""
        for name, password in owned(settings).items():
            if self.docker("start", self._name(SERVICES[name].host), check=False).returncode == 0:
                self._wait(SERVICES[name])
            else:
                self.create(name, password)

    def check_room(self) -> None:
        """Before anything new is made: a computer without memory would slow down everything on it."""
        if (free := free_memory()) is not None and free < NEEDED_MEMORY:
            raise AppRunError(f"This computer has only {free // 1024 ** 2} MB of memory free, and this needs about "
                              f"{NEEDED_MEMORY // 1024 ** 2} MB. Close a program and try again. Nothing was started.")

    def create(self, name: str, password: str) -> None:
        """A new container. Data from before is kept and gets this password."""
        service = SERVICES[name]
        if self.docker("image", "inspect", service.image, check=False).returncode != 0:
            raise AppRunError(f"{service.title} is not downloaded on this computer. Download it once with: docker pull {service.image}")
        if self.docker("network", "inspect", self.network, check=False).returncode != 0:
            self.docker("network", "create", "--internal", self.network)
        container = self._name(service.host)
        self.docker("rm", "--force", container, check=False)
        # Postgres' own administrator can sign in only from inside its container, so that password is not kept.
        self.docker("run", "--detach", "--name", container, "--pull", "never", "--network", self.network,
                    "--network-alias", service.host, *service.limits, *_COMMON, "--env", service.secret,
                    "--volume", f"{container}-data:{service.folder}", service.image, *service.command,
                    env={service.secret: password if name == "REDIS_URL" else secrets.token_hex(24)})
        self._wait(service)
        if name == "DATABASE_URL":
            self._sql("SELECT 'CREATE ROLE app LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'app')\\gexec\n"
                      "ALTER ROLE app PASSWORD :'word' NOSUPERUSER NOCREATEDB NOCREATEROLE;\n"
                      "SELECT 'CREATE DATABASE app OWNER app' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'app')\\gexec",
                      password)

    def _wait(self, service: Service) -> None:
        deadline = time.monotonic() + READY_SECONDS
        while self.docker("exec", self._name(service.host), *service.ready, check=False).returncode != 0:
            if time.monotonic() > deadline:
                raise AppRunError(f"{service.title} did not start in time. Your app was not changed.")
            time.sleep(1.0)

    def _sql(self, text: str, word: str = "") -> None:
        """As Postgres' administrator. ``word`` is a private value that never becomes part of a command line."""
        self.docker("exec", "--env", "WORD", "--env", "TEXT", self._name("db"), "sh", "-c",
                    'printf "%s\\n" "$TEXT" | psql -X -q -v ON_ERROR_STOP=1 -U postgres -v word="$WORD"',
                    env={"WORD": word, "TEXT": text})

    def states(self) -> dict[str, tuple[str, str]]:
        """What Docker holds now, by host name: its state and Docker's own words about it."""
        listed = self.docker("container", "ls", "--all", "--filter", f"name=-{self.key}$",
                             "--format", "{{.Names}}\t{{.State}}\t{{.Status}}")
        rows = [line.split("\t") for line in listed.stdout.splitlines()]
        return {host: (row[1], row[2]) for host in TITLES for row in rows if len(row) == 3 and row[0] == self._name(host)}

    def trouble(self, beside: str) -> str:
        """What is wrong with the parts that must run beside the app, such as ``db,worker``, or an empty string."""
        now = self.states() if beside else {}
        for host in filter(None, beside.split(",")):
            state, said = now.get(host, ("", ""))
            if state != "running":
                code = re.search(r"\((\d+)\)", said)
                return f"{TITLES[host]} stopped" + (f" (exit code {code[1]})." if code else ".")
        return ""

    def memory(self) -> dict[str, float]:
        """Bytes each part uses now. Docker takes about two seconds to say it."""
        names = {self._name(host): host for host, (state, _) in self.states().items() if state == "running"}
        if not names:
            return {}
        said = self.docker("stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}", *names, check=False)
        rows = [line.split("\t") for line in said.stdout.splitlines()]
        return {names[row[0]]: used for row in rows if len(row) == 2 and row[0] in names and (used := used_bytes(row[1])) is not None}

    def stop(self) -> None:
        """The data stays. Postgres and Redis get the time to finish writing."""
        for host in self.states():
            self.docker("stop", self._name(host), check=False)

    def delete(self) -> None:
        for service in SERVICES.values():
            self.docker("rm", "--force", self._name(service.host), check=False)
            self.docker("volume", "rm", "--force", f"{self._name(service.host)}-data")
        self.docker("network", "rm", self.network, check=False)

    def folder(self) -> Path:
        # Not inside MercurivOps' own backup folder: that one is cleaned up by its own rule.
        return backup_folder(home() / "app-backups", "mercurivops-app-backups") / self.key

    def backups(self) -> list[dict[str, Any]]:
        """Newest first."""
        found = [{"name": file.stem, "at": int(datetime.strptime(file.stem, "%Y%m%d-%H%M%S").timestamp()), "size": file.stat().st_size}
                 for file in self.folder().glob("*.dump") if re.fullmatch(r"\d{8}-\d{6}", file.stem)]
        return sorted(found, key=lambda item: item["name"], reverse=True)

    def backup_is_due(self) -> bool:
        newest = self.backups()[:1]
        return not newest or time.time() - newest[0]["at"] > DAY

    def backup(self) -> str:
        """Copy the database into the backup folder. It counts only after Postgres could read all of it back."""
        db, folder = self._name("db"), self.folder()
        folder.mkdir(parents=True, exist_ok=True)
        while (target := folder / f"{datetime.now():%Y%m%d-%H%M%S}.dump").exists():
            time.sleep(0.2)
        draft = target.with_suffix(".part")
        try:
            self.docker("exec", db, "pg_dump", "-U", "app", "-Fc", "-f", _BACKUP, "app", timeout=BACKUP_SECONDS)
            self.docker("exec", db, "pg_restore", "-f", "/dev/null", _BACKUP, timeout=BACKUP_SECONDS)
            self.docker("cp", f"{db}:{_BACKUP}", str(draft), timeout=BACKUP_SECONDS)
            draft.replace(target)
        except AppRunError as error:
            raise AppRunError(f"The backup could not be made. {error}") from None
        finally:
            draft.unlink(missing_ok=True)
            self.docker("exec", db, "rm", "-f", _BACKUP, check=False)
        for old in self.backups()[KEEP:]:
            (folder / f"{old['name']}.dump").unlink(missing_ok=True)
        return target.stem

    def restore(self, name: str, folder: Path | None = None) -> None:
        """Put a backup back. It is read into a second database first, so a backup that does not work changes nothing.

        ``folder`` is where the backup lies when it is another app's: a test copy starts with the live app's.
        """
        db = self._name("db")
        # The app's own role reads it in: a table made by the app must not run anything as the administrator.
        try:
            self._sql("DROP DATABASE IF EXISTS restoring;\nCREATE DATABASE restoring OWNER app;")
            self.docker("cp", str((folder or self.folder()) / f"{name}.dump"), f"{db}:{_BACKUP}", timeout=BACKUP_SECONDS)
            self.docker("exec", db, "pg_restore", "-U", "app", "-d", "restoring", "--single-transaction", "--exit-on-error",
                        _BACKUP, timeout=BACKUP_SECONDS)
            self._sql("DROP DATABASE IF EXISTS replaced WITH (FORCE);\n"
                      "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'app' \\g /dev/null\n"
                      "BEGIN;\nALTER DATABASE app RENAME TO replaced;\nALTER DATABASE restoring RENAME TO app;\nCOMMIT;\n"
                      "DROP DATABASE replaced WITH (FORCE);")
        finally:
            # The copy came in as root's file, so the container's own user cannot remove it. A half-read database goes too.
            self.docker("exec", "--user", "root", db, "sh", "-c", f"rm -f {_BACKUP}; dropdb -U postgres --if-exists restoring", check=False)
