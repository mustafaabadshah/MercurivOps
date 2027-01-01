"""Bounded live delivery of observable actions; disconnect is not cancellation."""
import contextvars
import queue
import secrets
import threading
import time

from langchain_core.callbacks import BaseCallbackHandler

from foundation import github
from foundation.agent_runtime.chat_contract import CHAT_EVENT_CONTRACT_VERSION, build_event


class RunCancelled(RuntimeError):
    pass


class CancellationCallback(BaseCallbackHandler):
    raise_error = True

    def __init__(self, control):
        self.control = control

    def on_llm_new_token(self, token, **kwargs):
        # Callback runs in the provider's consuming thread, not just in the
        # application's event reader. This stops further stream consumption.
        self.control.check()


class RunControl:
    def __init__(self, *, run_id=None, sink=None, start_sequence: int = 0):
        self.run_id = run_id or secrets.token_hex(16)
        self.sink = sink
        self.cancelled = threading.Event()
        self.lock = threading.RLock()
        self.sequence = max(0, int(start_sequence or 0))
        self.persist = None
        self.cancel_check = None
        self.watched_at = None  # when a live stream last looked at this run
        self.authority_check = None
        self.deadline_check = None
        self.pending_text = ""
        self.last_policy_check = 0.0

    def check(self, *, force=False):
        if self.deadline_check:
            self.deadline_check()
        if self.cancelled.is_set():
            self.cancelled.set()
            raise RunCancelled("Cancellation confirmed after in-flight work stopped; accepted external operations require their own receipts.")
        # Stream-token callbacks poll durable policy at a bounded cadence. Model
        # and tool admission force a fresh check; no permission cache admits work.
        now = time.monotonic()
        with self.lock:
            if force or now - self.last_policy_check >= .25:
                if self.authority_check is not None and not self.authority_check():
                    raise PermissionError("Current run access is unavailable.")
                if self.cancel_check and self.cancel_check():
                    self.cancelled.set()
                    raise RunCancelled("Cancellation confirmed after in-flight work stopped; accepted external operations require their own receipts.")
                self.last_policy_check = now

    def request_cancel(self):
        self.cancelled.set()
        self.emit("cancellation_requested", {})

    def emit(self, kind, payload):
        # Payloads are constructed by the runtime, never raw prompts or outputs.
        with self.lock:
            self.sequence += 1
            event = build_event(
                run_id=self.run_id,
                sequence=self.sequence,
                kind=kind,
                payload=payload,
                timestamp_ms=int(time.time() * 1000),
            )
            if self.persist and kind not in {"response_delta", "response_snapshot"}:
                self.persist(event)
            if self.sink:
                self.sink(event)

    def delta(self, text):
        self.check()
        self.pending_text += text
        # Hold incomplete lines so a credential split over provider chunks is
        # inspected as one value, including quoted password assignments.
        if "\n" in self.pending_text:
            ready, self.pending_text = self.pending_text.rsplit("\n", 1)
            self._public_text(ready + "\n")
        if len(self.pending_text) > 8192:
            self.pending_text = "[Oversized response line withheld]"

    def flush_text(self):
        self.check(force=True)
        self._public_text(self.pending_text)
        self.pending_text = ""

    def _public_text(self, text):
        if text:
            self.emit("response_delta", {"text": text if github.is_safe_model_answer(text) else "[Sensitive output withheld]"})


def outlive_page(parts):
    """Pass the parts on, and work through the rest when nobody listens any more, so the answer is saved."""
    listening, out = threading.Event(), queue.SimpleQueue()
    listening.set()

    def work():
        end = None
        try:
            for part in parts:
                if listening.is_set():
                    out.put((part, None))
        except BaseException as error:
            end = error
        finally:
            out.put((None, end))

    threading.Thread(target=contextvars.copy_context().run, args=(work,), name="mercurivops-answer", daemon=True).start()
    try:
        while True:
            part, end = out.get()
            if end is not None:
                raise end
            if part is None:
                return
            yield part
    finally:
        listening.clear()


def stream_call(call, control, encode, *, heartbeat_seconds: float = 10.0, max_wait_seconds: float = 120.0,
                stop_grace_seconds: float = 3.0):
    """Execute the synchronous graph on one owned thread/context, yield live SSE.

    Backpressure is bounded. Emits periodic heartbeat status events so the UI never
    appears silently frozen, and stops waiting with an explicit TimeoutError if the
    graph exceeds ``max_wait_seconds``.
    """
    outbound = queue.Queue(maxsize=64)
    detached, finished = threading.Event(), threading.Event()
    outcome = {}
    started_at = time.monotonic()
    last_heartbeat = started_at

    def offer(event):
        if detached.is_set():
            return
        try:
            outbound.put(event, timeout=1)
        except queue.Full:
            detached.set()

    control.sink = offer

    def work():
        try:
            outcome["result"] = call()
        except BaseException as exc:
            outcome["error"] = exc
        finally:
            finished.set()

    def _request_cancel():
        cancel_fn = getattr(control, "cancel", None)
        if callable(cancel_fn):
            try:
                cancel_fn()
            except Exception:
                pass
        else:
            ev = getattr(control, "cancelled", None)
            if hasattr(ev, "set"):
                ev.set()

    threading.Thread(target=work, name="mercurivops-graph", daemon=True).start()
    stop_seen_at = None
    last_stop_look = 0.0
    try:
        while not finished.is_set() or not outbound.empty():
            now_check = control.watched_at = time.monotonic()
            # Stop must end the reply even when the graph is blocked waiting on a model and cannot look.
            if not finished.is_set():
                if stop_seen_at is None and now_check - last_stop_look >= .5:
                    last_stop_look = now_check
                    saved = getattr(control, "cancel_check", None)
                    stopping = getattr(control, "cancelled", None)
                    if (stopping is not None and stopping.is_set()) or (saved and saved()):
                        stop_seen_at = now_check
                        _request_cancel()
                if stop_seen_at is not None and now_check - stop_seen_at >= stop_grace_seconds:
                    detached.set()
                    raise RunCancelled("Stopped. The model had not answered yet, so there is no reply.")
            if not finished.is_set() and now_check - started_at >= max_wait_seconds:
                _request_cancel()
                detached.set()
                raise TimeoutError(
                    f"Agent run exceeded {int(max_wait_seconds)}s without completing. "
                    "Cancellation was requested; retry or switch models."
                )
            try:
                yield encode(outbound.get(timeout=.25))
                last_heartbeat = time.monotonic()
            except queue.Empty:
                now = time.monotonic()
                elapsed = int(now - started_at)
                if not finished.is_set() and now - started_at >= max_wait_seconds:
                    _request_cancel()
                    detached.set()
                    raise TimeoutError(
                        f"Agent run exceeded {int(max_wait_seconds)}s without completing. "
                        "Cancellation was requested; retry or switch models."
                    ) from None
                if not finished.is_set() and now - last_heartbeat >= heartbeat_seconds:
                    last_heartbeat = now
                    remaining = max(0, int(max_wait_seconds - elapsed))
                    yield encode({
                        "contract_version": CHAT_EVENT_CONTRACT_VERSION,
                        "run_id": control.run_id,
                        "type": "status",
                        "stage": f"Still working… ({elapsed}s elapsed, timeout in {remaining}s)",
                    })
                continue
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]
    finally:
        detached.set()
