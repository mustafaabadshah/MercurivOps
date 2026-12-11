from __future__ import annotations

import random
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

T = TypeVar("T")

ProviderErrorClass = Literal[
    "AUTH_FAILURE",
    "QUOTA_EXHAUSTED",
    "TRANSIENT_RATE_LIMIT",
    "INVALID_REQUEST",
    "NETWORK_FAILURE",
    "UNKNOWN_ERROR",
]

DEFAULT_CONCURRENCY: dict[str, int] = {
    "groq": 1,
    "openai": 3,
    "deepseek": 2,
    "gemini": 3,
    "openrouter": 2,
    "local": 8,
}


@dataclass
class ProviderBudgetTracker:
    """Tracks per-provider calls, retries, rate limits, cooldowns, and token accounting."""

    calls: int = 0
    retries: int = 0
    rate_limit_hits: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    accumulated_retry_seconds: float = 0.0
    cooldown_until: float = 0.0
    last_error_class: str = ""
    last_error: str = ""


class ProviderCooldownError(RuntimeError):
    """Raised immediately when a provider is in active quota/rate-limit cooldown."""


def classify_provider_error(exc: Exception) -> ProviderErrorClass:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "authentication" in name or "401" in msg or "403" in msg or "invalid api key" in msg:
        return "AUTH_FAILURE"
    if "badrequest" in name or "400" in msg or "422" in msg or "invalid_request" in msg:
        return "INVALID_REQUEST"
    if "insufficient_quota" in msg or "quota" in msg or "tokens per day" in msg or "tpd" in msg:
        return "QUOTA_EXHAUSTED"
    if "ratelimit" in name or "429" in msg or "rate limit" in msg or "temporarily unavailable" in msg:
        return "TRANSIENT_RATE_LIMIT"
    if "timeout" in name or "connect" in name or "network" in msg:
        return "NETWORK_FAILURE"
    return "UNKNOWN_ERROR"


class ProviderReliabilityController:
    """Enforces provider concurrency caps, error-class-aware retries, Retry-After, and cooldown pause."""

    def __init__(self, *, max_accumulated_retry_seconds: float = 15.0) -> None:
        self._lock = threading.Lock()
        self._semaphores: dict[str, threading.Semaphore] = {}
        self.budgets: dict[str, ProviderBudgetTracker] = defaultdict(ProviderBudgetTracker)
        self.max_accumulated_retry_seconds = max_accumulated_retry_seconds

    def _semaphore_for(self, provider: str) -> threading.Semaphore:
        with self._lock:
            if provider not in self._semaphores:
                limit = DEFAULT_CONCURRENCY.get(provider, 2)
                self._semaphores[provider] = threading.Semaphore(limit)
            return self._semaphores[provider]

    @staticmethod
    def _is_rate_limit_or_transient(exc: Exception) -> bool:
        return classify_provider_error(exc) in {"QUOTA_EXHAUSTED", "TRANSIENT_RATE_LIMIT", "NETWORK_FAILURE"}

    @staticmethod
    def _extract_retry_after(exc: Exception) -> float | None:
        resp = getattr(exc, "response", None)
        headers = getattr(resp, "headers", None) if resp is not None else None
        if not headers:
            return None
        raw = headers.get("retry-after") or headers.get("Retry-After")
        if not raw:
            return None
        try:
            return min(max(float(raw), 0.5), 15.0)
        except (TypeError, ValueError):
            return None

    def execute_with_guard(
        self,
        provider: str,
        fn: Callable[[], T],
        *,
        max_retries: int = 1,
        base_delay: float = 1.5,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], float] = time.time,
        before_retry: Callable[[float], None] | None = None,
        slot_timeout: float | None = None,
    ) -> T:
        tracker = self.budgets[provider]
        now = now_fn()
        if tracker.cooldown_until > now:
            raise ProviderCooldownError(
                f"Provider `{provider}` is in cooldown for {round(tracker.cooldown_until - now, 1)}s "
                f"(last={tracker.last_error_class})."
            )

        sem = self._semaphore_for(provider)
        if not sem.acquire(timeout=slot_timeout):
            raise ProviderCooldownError(f"Provider `{provider}` had no available slot before the deadline.")
        try:
            if tracker.cooldown_until > now_fn():
                raise ProviderCooldownError(f"Provider `{provider}` is in cooldown.")
            attempt = 0
            retry_elapsed = 0.0
            while True:
                tracker.calls += 1
                try:
                    result = fn()
                    tracker.cooldown_until = 0.0
                    return result
                except Exception as exc:
                    err_cls = classify_provider_error(exc)
                    tracker.last_error_class = err_cls
                    tracker.last_error = type(exc).__name__
                    if err_cls == "QUOTA_EXHAUSTED":
                        tracker.rate_limit_hits += 1
                        tracker.cooldown_until = now_fn() + 120.0
                        raise
                    if err_cls in {"AUTH_FAILURE", "INVALID_REQUEST", "UNKNOWN_ERROR"} or attempt >= max_retries:
                        if err_cls == "TRANSIENT_RATE_LIMIT":
                            tracker.rate_limit_hits += 1
                            tracker.cooldown_until = now_fn() + 30.0
                        raise
                    retry_after = self._extract_retry_after(exc)
                    delay = (
                        retry_after
                        if retry_after is not None
                        else min(base_delay * (2**attempt) + random.uniform(0.1, 0.5), 10.0)
                    )
                    if retry_elapsed + delay > self.max_accumulated_retry_seconds:
                        tracker.rate_limit_hits += 1
                        tracker.cooldown_until = now_fn() + 30.0
                        raise
                    if before_retry is not None:
                        before_retry(delay)
                    tracker.retries += 1
                    tracker.rate_limit_hits += 1
                    tracker.accumulated_retry_seconds += delay
                    retry_elapsed += delay
                    attempt += 1
                    sleep_fn(delay)
        finally:
            sem.release()

    def record_usage(self, provider: str, messages: list[Any]) -> dict[str, int]:
        inp = 0
        out = 0
        for msg in messages:
            meta = getattr(msg, "usage_metadata", None)
            if isinstance(meta, dict):
                inp += int(meta.get("input_tokens") or 0)
                out += int(meta.get("output_tokens") or 0)
        tracker = self.budgets[provider]
        tracker.total_input_tokens += inp
        tracker.total_output_tokens += out
        return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}


def select_model_for_task(provider: str, task_type: str, configured_model: str | None = None) -> str | None:
    """Route lightweight tasks to efficient models and complex engineering to stronger models."""
    if configured_model and task_type == "auto":
        return configured_model
    if provider == "groq":
        if task_type in {"chat", "classify"}:
            return "openai/gpt-oss-20b"
        if task_type in {"planning", "coding", "review"}:
            return "openai/gpt-oss-120b"
    return configured_model
