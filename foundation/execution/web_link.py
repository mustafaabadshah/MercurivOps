"""A temporary web link to one running app, open only to the email addresses its owner typed.

It is a protected Cloudflare Quick Tunnel: no account, a code by email, a new address each time. The program that
connects runs inside the app's own network, so it can reach that app and nothing else on this computer. The time limit
is part of its container, so a link ends even when MercurivOps is not there to close it.
"""
import contextlib
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from foundation.execution.local_app import BUILD_SECONDS, AppRunError, LocalApp
from foundation.execution.model_tracking import _failed, _run

NAME = "mercurivops-link-"
IMAGE = "mercurivops-link:1"
FOLDER = Path(__file__).resolve().parents[2] / "deploy" / "web-link"
HOURS = (1, 4, 8)
MAX_PEOPLE = 10
EMAIL = re.compile(r"[^@\s,*\"']{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+")
_ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
SIGN_IN = "https://login.trycloudflare.com/"
CHECK_SECONDS = 150
TRIES = 6  # Cloudflare's program gives up after about 15 seconds


class WebLinks:
    """Links are kept in memory only: starting MercurivOps closes any that were left."""

    def __init__(self, *, run: Callable = _run, fetch: Callable = httpx.get, wait: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        self._docker, self._fetch, self._wait, self._clock = run, fetch, wait, clock
        self._links: dict[str, dict[str, Any]] = {}
        self._busy = threading.Lock()

    def view(self, app: Any) -> dict[str, Any]:
        link = self._links.get(app.name, {})
        return {"state": link.get("state", "CLOSED"), "url": link.get("url", ""), "until": link.get("until", 0),
                "people": link.get("people", 0), "detail": link.get("detail", "")}

    def begin(self, app: Any, emails: list[str], hours: int) -> Callable[[], str]:
        """Check the request and reserve the link. The returned job opens it and says how that ended."""
        people = sorted({email.strip().lower() for email in emails})
        if not people or len(people) > MAX_PEOPLE or not all(EMAIL.fullmatch(email) for email in people):
            raise AppRunError(f"Type 1 to {MAX_PEOPLE} full email addresses.")
        if hours not in HOURS:
            raise AppRunError("Choose 1, 4 or 8 hours.")
        found = app.current()
        if not found or app.failure(found):
            raise AppRunError("The app is not running, so there is nothing to share.")
        with self._busy:
            if self._links.get(app.name, {}).get("state") in ("OPENING", "OPEN"):
                raise AppRunError("This app already has a link. Close it first.")
            link = self._links[app.name] = {"state": "OPENING", "app": found["id"], "people": len(people)}
        return lambda: self._open(app, link, found["image"], people, hours)

    def _open(self, app: Any, link: dict[str, Any], image: str, people: list[str], hours: int) -> str:
        try:
            for _ in range(TRIES):
                if self._links.get(app.name) is not link:
                    raise AppRunError("The link was closed while it was opening.")
                self._start(app, image, people, hours)
                until = int(self._clock()) + hours * 3600
                if url := self._address(app.name):
                    break
                self._wait(5.0)
            else:
                raise AppRunError("Cloudflare's free link service did not answer, so there is no link. Your app is fine. "
                                  "Check the internet connection, or try again in a few minutes.")
            self._check(url)
            with self._busy:
                if self._links.get(app.name) is not link:
                    raise AppRunError("The link was closed while it was opening.")
                link.update(state="OPEN", url=url, until=until)
            return "open"
        except Exception as error:
            why = str(error) if isinstance(error, AppRunError) else "The link could not be opened."
            try:
                self._remove(app.name)
            except AppRunError as left:
                why = f"{why} {left}"
            if self._links.get(app.name) is link:
                self._links[app.name] = {"state": "CLOSED", "detail": why}
            return why

    def _start(self, app: Any, image: str, people: list[str], hours: int) -> None:
        if self._docker(["image", "inspect", IMAGE], 30.0).returncode != 0:
            built = self._docker(["build", "--tag", IMAGE, str(FOLDER)], BUILD_SECONDS)
            if built.returncode != 0:
                raise _failed("The link's program could not be prepared", built)
        self._remove(app.name)
        # The link shares the app's network, so its program can also reach the app's own database. Only the password stops it.
        done = self._docker([
            "run", "--detach", "--rm", "--name", self._name(app.name), "--network", f"container:{app.name}",
            "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64", "--cap-drop", "ALL", "--read-only",
            "--security-opt", "no-new-privileges", IMAGE, "timeout", "--kill-after=5", str(hours * 3600),
            "cloudflared", "tunnel", "--no-autoupdate", "--output", "json", "--metrics", "127.0.0.1:0", "--grace-period", "2s",
            "--url", f"http://127.0.0.1:{app._image_port(image)}", "--allowed-mail", ",".join(people)], 60.0)
        if done.returncode != 0:
            # Docker can repeat the command, and with it the addresses.
            raise AppRunError("Docker could not start the link.")

    def _address(self, app_name: str) -> str:
        for _ in range(40):
            said = self._docker(["logs", self._name(app_name)], 20.0)
            text = said.stdout + said.stderr
            if found := _ADDRESS.search(text):
                if "protected quick Tunnel" not in text:
                    raise AppRunError("Cloudflare did not confirm that the link is protected, so it was closed.")
                return found[0]
            if said.returncode != 0:
                break
            self._wait(1.0)
        return ""

    def _check(self, url: str) -> None:
        """Open the link as a stranger. Only a sign-in page is right; an app that shows itself closes the link."""
        # A name asked for too early is remembered as missing for a minute.
        self._wait(12.0)
        passed: set[str] = set()
        for _ in range(CHECK_SECONDS // 10):
            for path in ("/", "/health"):
                try:
                    answer = self._fetch(url + path, timeout=10.0, follow_redirects=False, trust_env=False)
                except httpx.HTTPError:
                    continue
                if answer.is_redirect and answer.headers["location"].startswith(SIGN_IN):
                    passed.add(path)
                elif answer.status_code < 500:  # Cloudflare answers 502 or 530 while a new link is not ready
                    raise AppRunError("The app could be seen without signing in, so the link was closed at once.")
            if len(passed) == 2:
                return
            self._wait(10.0)
        raise AppRunError("The link could not be checked from outside, so it was closed. Try again in a few minutes.")

    @staticmethod
    def _name(app_name: str) -> str:
        return NAME + app_name.rsplit("-", 1)[-1]

    def _remove(self, app_name: str) -> None:
        done = self._docker(["rm", "--force", self._name(app_name)], 60.0)
        if done.returncode != 0 and "no such container" not in done.stderr.lower():
            raise AppRunError("Docker could not close the link. Stop the app or quit Docker to end it now.")

    def close(self, app: Any) -> None:
        self._links.pop(app.name, None)
        self._remove(app.name)

    def close_all(self) -> None:
        with contextlib.suppress(AppRunError):  # Docker is off or missing, so nothing is open
            listed = self._docker(["container", "ls", "--all", "--quiet", "--filter", f"name=^{NAME}"], 30.0)
            if found := listed.stdout.split():
                self._docker(["rm", "--force", *found], 60.0)
        self._links.clear()

    def tidy(self, app_for: Callable[[str], Any] = LocalApp) -> None:
        """Forget links that ended, and close those whose app was replaced or stopped."""
        for app_name, link in list(self._links.items()):
            if link["state"] != "OPEN":
                continue
            found = app_for(app_name.rsplit("-", 1)[-1]).current()
            why = "The time is over." if self._clock() >= link["until"] else \
                "" if found and found["running"] and found["id"] == link["app"] else "The app was stopped or updated."
            if not why and self._docker(["container", "inspect", self._name(app_name)], 30.0).returncode != 0:
                why = "The connection to Cloudflare ended."
            if why:
                self._remove(app_name)
                self._links[app_name] = {"state": "CLOSED", "detail": f"The last link is closed. {why}"}
