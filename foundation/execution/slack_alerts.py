"""Tell the owner's Slack channel when an app MercurivOps runs breaks, slows down or recovers.

Only fixed sentences are sent, never the app's output. The webhook address works like a password: it is kept
encrypted, sent only to Slack, and never returned, logged or given to the model. Alerts leave from this computer,
so none are sent while MercurivOps is off; one that Slack did not take is tried again for an hour and then shown as lost.
"""
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from foundation.execution.app_server import folder
from foundation.execution.local_app import AppRunError

logger = logging.getLogger(__name__)
ADDRESS = re.compile(r"https://hooks\.slack\.com/services/T[A-Z0-9]{4,20}/B[A-Z0-9]{4,20}/[A-Za-z0-9]{16,40}")
KEEP_TRYING = 3600
MOST_WAITING = 20
SLOW_SECONDS = 3.0
MEMORY_SHARE = 0.9
REFUSED = "Slack refused this address. It may have been removed in Slack. Connect it again."


class SlackAlerts:
    def __init__(self, *, seal: Callable[[str], str], unseal: Callable[[str], str], path: Path | None = None,
                 post: Callable = httpx.post, clock: Callable[[], float] = time.time):
        self._seal, self._unseal, self._path, self._post, self._clock = seal, unseal, path, post, clock
        self._lock = threading.RLock()  # the settings file
        self._sending = threading.Lock()  # two watchers must not send the same alert twice

    def _file(self) -> Path:
        return self._path or folder() / "slack-alerts.json"

    def _read(self) -> dict[str, Any]:
        try:
            return json.loads(self._file().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise AppRunError("The saved Slack settings cannot be read.") from None

    def _change(self, workspace_id: str, change: Callable[[dict[str, Any]], None]) -> None:
        """Change one connected workspace's settings. Nothing happens when it is not connected."""
        with self._lock:
            everything = self._read()
            if workspace_id not in everything:
                return
            change(everything[workspace_id])
            self._write(everything)

    def _write(self, everything: dict[str, Any]) -> None:
        file = self._file()
        file.parent.mkdir(parents=True, exist_ok=True)
        draft = file.with_suffix(".tmp")
        draft.write_text(json.dumps(everything), encoding="utf-8")
        draft.replace(file)

    def _send(self, address: str, text: str) -> tuple[bool, bool, str]:
        """(sent, worth trying again, what to show). The address never appears in the text shown."""
        try:
            said = self._post(address, json={"text": text}, timeout=5.0, follow_redirects=False)
        except httpx.HTTPError:
            return False, True, "Slack could not be reached."
        if said.status_code == 200:
            return True, False, ""
        if said.status_code == 429 or said.status_code >= 500:
            return False, True, f"Slack is busy (answer {said.status_code})."
        return False, False, REFUSED

    def connect(self, workspace_id: str, address: str) -> None:
        """Kept only after Slack accepted a test message."""
        if not ADDRESS.fullmatch(address):
            raise AppRunError("This is not a Slack webhook address. It starts with https://hooks.slack.com/services/")
        text = "MercurivOps is connected. Alerts about your apps will arrive here."
        sent, _again, problem = self._send(address, text)
        if not sent:
            raise AppRunError(problem)
        with self._lock:
            everything = self._read()
            everything[workspace_id] = {"address": self._seal(address), "on": True, "waiting": [], "high": [],
                                        "last": {"text": text, "at": int(self._clock()), "sent": True, "detail": ""}}
            self._write(everything)

    def test(self, workspace_id: str) -> None:
        with self._lock:
            kept = self._read().get(workspace_id)
        if not kept:
            raise AppRunError("Slack is not connected.")
        text = "Test message from MercurivOps."
        sent, _again, problem = self._send(self._unseal(kept["address"]), text)
        self._change(workspace_id, lambda one: one.update(
            last={"text": text, "at": int(self._clock()), "sent": sent, "detail": problem}))
        if not sent:
            raise AppRunError(problem)

    def turn(self, workspace_id: str, on: bool) -> None:
        def change(one: dict[str, Any]) -> None:
            one["on"] = on
            if not on:
                one["waiting"], one["high"] = [], []
        self._change(workspace_id, change)

    def remove(self, workspace_id: str) -> None:
        with self._lock:
            everything = self._read()
            if everything.pop(workspace_id, None) is not None:
                self._write(everything)

    def status(self, workspace_id: str) -> dict[str, Any]:
        with self._lock:
            kept = self._read().get(workspace_id)
        if not kept:
            return {"state": "NOT_CONNECTED", "on": False, "waiting": 0, "last": None}
        last = kept["last"]
        return {"state": "CONNECTED" if last["sent"] else "PROBLEM", "on": kept["on"],
                "waiting": len(kept["waiting"]), "last": last}

    def tell(self, workspace_id: str, text: str) -> None:
        """Queue one alert. It must never stop the watcher, so a problem here is only logged."""
        def change(one: dict[str, Any]) -> None:
            if one["on"]:
                safe = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")[:500]
                one["waiting"] = [*one["waiting"], {"text": safe, "at": int(self._clock())}][-MOST_WAITING:]
        try:
            self._change(workspace_id, change)
        except (AppRunError, OSError):
            logger.warning("slack_alerts.not_queued")

    def warn(self, workspace_id: str, key: str, active: bool, began: str, ended: str) -> None:
        """One message when something becomes too high and one when it is normal again, across restarts too."""
        try:
            with self._lock:
                kept = self._read().get(workspace_id)
                if not kept or not kept["on"] or (key in kept["high"]) == active:
                    return
                self._change(workspace_id, lambda one: one.update(
                    high=[*one["high"], key] if active else [item for item in one["high"] if item != key]))
                self.tell(workspace_id, began if active else ended)
        except (AppRunError, OSError):
            logger.warning("slack_alerts.not_queued")

    def deliver(self) -> None:
        """Send what is waiting, oldest first. Called on every look the watcher takes."""
        if not self._sending.acquire(blocking=False):
            return
        try:
            with self._lock:
                everything = self._read()
            for workspace_id, kept in everything.items():
                for item in kept["waiting"]:
                    if not self._deliver_one(workspace_id, kept["address"], item):
                        break
        except (AppRunError, OSError):
            logger.warning("slack_alerts.not_sent")
        finally:
            self._sending.release()

    def _deliver_one(self, workspace_id: str, address: str, item: dict[str, Any]) -> bool:
        sent, again, problem = self._send(self._unseal(address), item["text"])
        now = int(self._clock())
        waits = again and now - item["at"] < KEEP_TRYING

        def change(one: dict[str, Any]) -> None:
            one["last"] = {"text": item["text"], "at": now, "sent": sent,
                           "detail": problem + (" Trying again." if waits else " This alert was not sent." if not sent else "")}
            if not waits and item in one["waiting"]:
                one["waiting"].remove(item)
        self._change(workspace_id, change)
        return sent
