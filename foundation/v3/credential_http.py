"""Keep credential-bearing transport diagnostics out of application logs."""
import logging
from contextlib import contextmanager
from contextvars import ContextVar

_protected = ContextVar("credential_http", default=False)


class _ProtectedTransportFilter(logging.Filter):
    def filter(self, record):
        return not _protected.get()


# Installed HTTPX/httpcore sync logger names. Filters are context-local; unrelated
# requests retain their diagnostics and deterministic audit/runtime events remain.
for _name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_name).addFilter(_ProtectedTransportFilter())


@contextmanager
def credential_http():
    token = _protected.set(True)
    try:
        yield
    finally:
        _protected.reset(token)
