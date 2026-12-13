"""Bounded live delivery of observable actions; disconnect is not cancellation."""
import queue
import secrets
import threading
import time

from langchain_core.callbacks import BaseCallbackHandler

from foundation import github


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
    def __init__(self, *, run_id=None, sink=None):
        self.run_id = run_id or secrets.token_hex(16)
        self.sink = sink
        self.cancelled = threading.Event()
        self.lock = threading.RLock()
        self.sequence = 0
        self.persist = None
        self.cancel_check = None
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
            event = {"run_id": self.run_id, "sequence": self.sequence, "type": kind,
                     "timestamp_ms": int(time.time() * 1000), "payload": payload}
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
            self.emit("response_delta", {"text": text if github.safe_text(text) else "[Sensitive output withheld]"})


def stream_call(call, control, encode):
    """Execute the synchronous graph on one owned thread/context, yield live SSE.

    Backpressure is bounded. A stalled/disconnected consumer detaches delivery;
    work continues within its run limits and durable recovery remains authoritative.
    """
    outbound = queue.Queue(maxsize=64)
    detached, finished = threading.Event(), threading.Event()
    outcome = {}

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

    threading.Thread(target=work, name="mercurivops-graph", daemon=True).start()
    try:
        while not finished.is_set() or not outbound.empty():
            try:
                yield encode(outbound.get(timeout=.25))
            except queue.Empty:
                continue
        if "error" in outcome:
            raise outcome["error"]
        return outcome["result"]
    finally:
        detached.set()
