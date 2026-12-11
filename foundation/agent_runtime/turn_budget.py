from __future__ import annotations

import threading
import time
from collections.abc import Callable

from langchain.agents.middleware import AgentMiddleware

from foundation.agent_runtime.reliability import ProviderReliabilityController


class TurnBudgetExceeded(RuntimeError):
    """The next operation cannot start within the run's remaining limits."""


class TurnBudget(AgentMiddleware):
    """Share a deadline and operation counters across the supervisor and specialists."""

    def __init__(
        self,
        provider: str,
        reliability: ProviderReliabilityController,
        *,
        duration: float = 90,
        model_calls: int = 12,
        tool_calls: int = 24,
        delegations: int = 4,
        retry_seconds: float = 15,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider = provider
        self.reliability = reliability
        self.clock = clock
        self.deadline = clock() + duration
        self.model_calls = model_calls
        self.tool_calls = tool_calls
        self.delegations = delegations
        self.retry_seconds = retry_seconds
        self.lock = threading.Lock()

    def remaining_time(self) -> float:
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise TurnBudgetExceeded("Agent turn deadline reached.")
        return remaining

    def charge_retry(self, delay: float) -> None:
        with self.lock:
            if delay >= self.remaining_time() or delay > self.retry_seconds:
                raise TurnBudgetExceeded("Agent turn retry budget exhausted.")
            self.retry_seconds -= delay

    def wrap_model_call(self, request, handler):
        def call():
            with self.lock:
                self.remaining_time()
                if self.model_calls <= 0:
                    raise TurnBudgetExceeded("Agent turn model-call limit reached.")
                self.model_calls -= 1
            return handler(request)

        return self.reliability.execute_with_guard(
            self.provider, call, before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
        )

    def wrap_tool_call(self, request, handler):
        delegate = request.tool_call.get("name") == "task"
        with self.lock:
            self.remaining_time()
            if self.tool_calls <= 0 or (delegate and self.delegations <= 0):
                raise TurnBudgetExceeded("Agent turn tool or delegation limit reached.")
            self.tool_calls -= 1
            if delegate:
                self.delegations -= 1
        return handler(request)
