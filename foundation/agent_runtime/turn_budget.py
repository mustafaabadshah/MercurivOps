from __future__ import annotations

import threading
import time
from collections.abc import Callable

from langchain.agents.middleware import AgentMiddleware

from foundation.agent_runtime.allowance import OUTPUT_LIMIT, request_capacity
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
        durable=None,
        identity=None,
        control=None,
        authority_fn=None,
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
        self.durable, self.identity = durable, identity or {"effective_provider": provider}
        self.control, self.authority_fn = control, authority_fn
        self.reported_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "uncertain_calls": 0}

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

    def check_deadline(self):
        self.remaining_time()
        if self.durable:
            self.durable.check_deadline()

    def wrap_model_call(self, request, handler):
        def call():
            if self.control:
                self.control.check(force=True)
            if self.authority_fn is not None and not self.authority_fn():
                raise PermissionError("Current run access is unavailable.")
            with self.lock:
                self.remaining_time()
                if self.model_calls <= 0:
                    raise TurnBudgetExceeded("Agent turn model-call limit reached.")
                self.model_calls -= 1
            reservation = self.durable.reserve(request_capacity(request), self.identity) if self.durable else None
            bounded = request.override(model_settings={**request.model_settings, "max_tokens": OUTPUT_LIMIT})
            try:
                response = handler(bounded)
            except BaseException:
                with self.lock:
                    self.reported_usage["uncertain_calls"] += 1
                if reservation:
                    self.durable.settle(reservation)
                raise
            measured_response = getattr(response, "model_response", response)
            messages = getattr(measured_response, "result", [measured_response])
            usages = [getattr(message, "usage_metadata", None) for message in messages]
            usage = {key: sum(item[key] for item in usages) for key in ("input_tokens", "output_tokens")} if usages and all(
                isinstance(item, dict) and all(isinstance(item.get(key), int) and not isinstance(item[key], bool) and item[key] >= 0
                for key in ("input_tokens", "output_tokens")) for item in usages) else None
            with self.lock:
                if usage is None:
                    self.reported_usage["uncertain_calls"] += 1
                else:
                    self.reported_usage["input_tokens"] += usage["input_tokens"]
                    self.reported_usage["output_tokens"] += usage["output_tokens"]
                    self.reported_usage["total_tokens"] += usage["input_tokens"] + usage["output_tokens"]
                    self.reliability.record_usage(self.provider, messages)
            if reservation:
                self.durable.settle(reservation, usage)
            return response

        return self.reliability.execute_with_guard(
            self.provider, call, before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
        )

    def wrap_tool_call(self, request, handler):
        if self.control:
            self.control.check(force=True)
        if self.authority_fn is not None and not self.authority_fn():
            raise PermissionError("Current run access is unavailable.")
        delegate = request.tool_call.get("name") == "task"
        with self.lock:
            self.remaining_time()
            if self.tool_calls <= 0 or (delegate and self.delegations <= 0):
                raise TurnBudgetExceeded("Agent turn tool or delegation limit reached.")
            self.tool_calls -= 1
            if delegate:
                self.delegations -= 1
        if self.durable:
            self.durable.charge_tool(delegate=delegate)
        return handler(request)
