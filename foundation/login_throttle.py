"""Sliding-window limit on failed password sign-ins.

State is per process. Several API replicas each keep their own window, so put a
shared limit at the ingress as well before scaling out.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque

from fastapi import HTTPException

WINDOW_SECONDS = 15 * 60
MAX_FAILURES_PER_ACCOUNT = 5
# Generous, because every user behind one reverse proxy shares an address.
MAX_FAILURES_PER_CLIENT = 100
MAX_KEYS = 10_000


class LoginThrottle:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.failures: OrderedDict[tuple[str, ...], deque[float]] = OrderedDict()

    def _limits(self, identity: str, client: str):
        return ((("account", identity, client), MAX_FAILURES_PER_ACCOUNT),
                (("client", client), MAX_FAILURES_PER_CLIENT))

    def check(self, identity: str, client: str) -> None:
        now = self.clock()
        with self.lock:
            for key, limit in self._limits(identity, client):
                seen = self.failures.get(key)
                while seen and now - seen[0] >= WINDOW_SECONDS:
                    seen.popleft()
                if seen and len(seen) >= limit:
                    retry = int(WINDOW_SECONDS - (now - seen[0])) + 1
                    raise HTTPException(429, "Too many failed sign-in attempts. Try again later.",
                                        headers={"Retry-After": str(retry)})

    def failed(self, identity: str, client: str) -> None:
        with self.lock:
            for key, limit in self._limits(identity, client):
                self.failures.setdefault(key, deque(maxlen=limit)).append(self.clock())
                self.failures.move_to_end(key)
            while len(self.failures) > MAX_KEYS:
                self.failures.popitem(last=False)

    def succeeded(self, identity: str, client: str) -> None:
        with self.lock:
            self.failures.pop(("account", identity, client), None)
