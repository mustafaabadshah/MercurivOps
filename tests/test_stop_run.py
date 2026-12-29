"""Stop ends a reply even while the model has not answered."""
import threading
import time

import pytest

from foundation.agent_runtime.events import RunCancelled, RunControl, stream_call


def _run(control, release, **kwargs):
    stream = stream_call(lambda: release.wait(30), control, lambda item: item, max_wait_seconds=20.0,
                         stop_grace_seconds=0.2, **kwargs)
    for _ in stream:
        pass


@pytest.mark.parametrize("how", ["button", "saved request"])
def test_stop_ends_a_silent_reply(how):
    control, release = RunControl(), threading.Event()
    asked = threading.Event()
    if how == "saved request":
        control.cancel_check = asked.is_set  # a Stop that reached only the database
    stop = control.request_cancel if how == "button" else asked.set
    threading.Timer(0.3, stop).start()
    started = time.monotonic()
    try:
        with pytest.raises(RunCancelled):
            _run(control, release)
    finally:
        release.set()
    assert time.monotonic() - started < 5


def test_a_reply_that_finishes_after_stop_keeps_its_own_result():
    control, release = RunControl(), threading.Event()
    threading.Timer(0.1, control.request_cancel).start()
    threading.Timer(0.2, release.set).start()
    _run(control, release)


def test_a_stream_records_that_it_is_still_being_watched():
    control, release = RunControl(), threading.Event()
    assert control.watched_at is None
    threading.Timer(0.1, release.set).start()
    _run(control, release)
    assert time.monotonic() - control.watched_at < 5
