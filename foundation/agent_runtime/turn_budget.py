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
        duration: float = 150,
        model_calls: int = 16,
        tool_calls: int = 24,
        delegations: int = 4,
        retry_seconds: float = 15,
        clock: Callable[[], float] = time.monotonic,
        durable=None,
        identity=None,
        control=None,
        authority_fn=None,
        fallback_llm=None,
        fallback_provider: str | None = None,
        fallback_identity=None,
        fallback_authority_fn=None,
        fallback_used_callback=None,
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
        self.fallback_llm = fallback_llm
        self.fallback_provider = fallback_provider or provider
        self.fallback_identity = fallback_identity or self.identity
        self.fallback_authority_fn = fallback_authority_fn
        self.fallback_used_callback = fallback_used_callback
        self.fallback_active = False
        self.fallback_used = False
        self.reported_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "reasoning_tokens": 0,
            "model_calls_used": 0,
            "tool_calls_used": 0,
            "delegations_used": 0,
            "uncertain_calls": 0,
            "usage_known": False,
        }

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

    def _charge_model_call(self) -> None:
        with self.lock:
            self.remaining_time()
            if self.model_calls <= 0:
                raise TurnBudgetExceeded("Agent turn model-call limit reached.")
            self.model_calls -= 1
            self.reported_usage["model_calls_used"] += 1

    @staticmethod
    def _fallback_eligible(exc: BaseException) -> bool:
        if isinstance(exc, (PermissionError, TurnBudgetExceeded)):
            return False
        if type(exc).__name__ in {"RunCancelled", "AllowanceExceeded", "TenantCheckpointError"}:
            return False
        try:
            from foundation import models
            if isinstance(exc, models.ProviderError):
                return True
        except Exception:
            pass
        try:
            from foundation.agent_runtime.reliability import classify_provider_error
            return classify_provider_error(exc) in {
                "AUTH_FAILURE", "QUOTA_EXHAUSTED", "TRANSIENT_RATE_LIMIT", "NETWORK_FAILURE",
            }
        except Exception:
            return False

    def _invoke_model(self, request, handler, *, identity, provider: str, model_override=None):
        reservation = self.durable.reserve(request_capacity(request), identity) if self.durable else None
        bounded = request.override(model_settings={**request.model_settings, "max_tokens": OUTPUT_LIMIT})
        if model_override is not None:
            bounded = bounded.override(model=model_override)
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
                cache_read = 0
                cache_write = 0
                reasoning = 0
                for item in usages:
                    in_det = item.get("input_token_details") if isinstance(item.get("input_token_details"), dict) else {}
                    out_det = item.get("output_token_details") if isinstance(item.get("output_token_details"), dict) else {}
                    cache_read += int(in_det.get("cache_read") or 0)
                    cache_write += int(in_det.get("cache_creation") or 0)
                    reasoning += int(out_det.get("reasoning") or 0)
                self.reported_usage["input_tokens"] += usage["input_tokens"]
                self.reported_usage["output_tokens"] += usage["output_tokens"]
                self.reported_usage["total_tokens"] += usage["input_tokens"] + usage["output_tokens"]
                self.reported_usage["cache_read_tokens"] += cache_read
                self.reported_usage["cache_write_tokens"] += cache_write
                self.reported_usage["reasoning_tokens"] += reasoning
                self.reported_usage["usage_known"] = self.reported_usage["uncertain_calls"] == 0
                self.reliability.record_usage(provider, messages)
        if reservation:
            self.durable.settle(reservation, usage)
        return response

    def _fallback_allowed(self) -> bool:
        if self.authority_fn is not None and not self.authority_fn():
            return False
        if self.fallback_authority_fn is not None and not self.fallback_authority_fn():
            return False
        return True

    def wrap_model_call(self, request, handler):
        def call():
            if self.control:
                self.control.check(force=True)
            if self.authority_fn is not None and not self.authority_fn():
                raise PermissionError("Current run access is unavailable.")
            if self.fallback_active and self.fallback_llm is not None:
                if not self._fallback_allowed():
                    raise PermissionError("Fallback model access is unavailable.")
                self._charge_model_call()
                return self.reliability.execute_with_guard(
                    self.fallback_provider,
                    lambda: self._invoke_model(
                        request, handler, identity=self.fallback_identity,
                        provider=self.fallback_provider, model_override=self.fallback_llm,
                    ),
                    before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
                )
            self._charge_model_call()
            try:
                return self._invoke_model(request, handler, identity=self.identity, provider=self.provider)
            except BaseException as exc:
                if self.fallback_llm is None or not self._fallback_eligible(exc) or not self._fallback_allowed():
                    raise
                if self.control:
                    self.control.check(force=True)
                self._charge_model_call()
                self.fallback_active = True
                self.fallback_used = True
                if self.fallback_used_callback is not None:
                    self.fallback_used_callback()
                return self.reliability.execute_with_guard(
                    self.fallback_provider,
                    lambda: self._invoke_model(
                        request, handler, identity=self.fallback_identity,
                        provider=self.fallback_provider, model_override=self.fallback_llm,
                    ),
                    before_retry=self.charge_retry, slot_timeout=self.remaining_time(),
                )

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
            self.reported_usage["tool_calls_used"] += 1
            if delegate:
                self.delegations -= 1
                self.reported_usage["delegations_used"] += 1
        if self.durable:
            self.durable.charge_tool(delegate=delegate)
        return handler(request)
