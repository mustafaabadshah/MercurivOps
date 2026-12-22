"""Keep credential-bearing transport diagnostics out of application logs."""
from __future__ import annotations

import logging
import re
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit

from foundation import github

_protected = ContextVar("credential_http", default=False)

# Connected-account references (Composio uses ``ca_`` prefixed identifiers).
# Common TLS/CA field names are excluded so unrelated safe identifiers stay readable.
_CONNECTED_ACCOUNT_SAFE_NAMES = (
    "certificates|certificate|certs|cert|bundles|bundle|chains|chain|files|file|"
    "paths|path|keys|key|pem|der|crl|stores|store|fingerprints|fingerprint|"
    "sha512|sha384|sha256|sha1"
)
CONNECTED_ACCOUNT_REF = re.compile(
    r"(?<![A-Za-z0-9])ca_(?!(?:" + _CONNECTED_ACCOUNT_SAFE_NAMES + r")\b)"
    r"[A-Za-z0-9][A-Za-z0-9_-]*"
)
CONNECTED_ACCOUNT_PATH = re.compile(
    r"(?i)(/connected_accounts/)(?!link(?:\b|/))([A-Za-z0-9._~-]+)"
)
_URL_PATTERN = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s\"'<>]+")
_SECRET_HEADER_PATTERN = re.compile(
    r"(?i)\b(?:b['\"]?)?(?:authorization|proxy-authorization|x-api-key|x-auth-token|api-key|"
    r"x-goog-api-key|cookie|set-cookie)(?:['\"]?\s*[:=,]\s*b?['\"]?)[^\r\n'\"\]\}]+['\"]?"
)
_BEARER_PATTERN = re.compile(r"(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}")

_HTTP_LOGGER_NAMES = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


def redact_connected_account_refs(text: str) -> tuple[str, int]:
    """Redact connected-account references and account-ID path segments."""
    count = 0

    def _redact_ref(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return "[REDACTED]"

    def _redact_path(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{match.group(1)}[REDACTED]"

    cleaned = CONNECTED_ACCOUNT_REF.sub(_redact_ref, text)
    cleaned = CONNECTED_ACCOUNT_PATH.sub(_redact_path, cleaned)
    return cleaned, count


def _redact_url(match: re.Match[str]) -> str:
    raw = match.group(0)
    try:
        parts = urlsplit(raw)
    except ValueError:
        return "[REDACTED_URL]"
    if not parts.scheme or not parts.netloc:
        return "[REDACTED_URL]"
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return f"{parts.scheme.lower()}://{netloc}/[REDACTED]"


def sanitize_http_text(value: str) -> str:
    """Redact URLs, connected-account references, headers, and credentials from HTTP diagnostics."""
    if not isinstance(value, str) or not value:
        return value
    cleaned = _URL_PATTERN.sub(_redact_url, value)
    cleaned, _ = redact_connected_account_refs(cleaned)
    cleaned = _SECRET_HEADER_PATTERN.sub("[REDACTED]", cleaned)
    cleaned = _BEARER_PATTERN.sub("[REDACTED]", cleaned)
    cleaned = github.CREDENTIAL.sub("[REDACTED]", cleaned)
    return cleaned


def _sanitize_transport_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:
        message = str(record.msg)
    record.msg = sanitize_http_text(message)
    record.args = None
    if record.exc_info:
        try:
            exc_text = "".join(traceback.format_exception(*record.exc_info))
        except Exception:
            exc_value = (
                record.exc_info[1]
                if isinstance(record.exc_info, tuple) and len(record.exc_info) > 1
                else None
            )
            exc_text = f"{type(exc_value).__name__}: {exc_value}" if exc_value is not None else "Exception"
        record.exc_text = sanitize_http_text(exc_text)
        record.exc_info = None
    elif record.exc_text:
        record.exc_text = sanitize_http_text(str(record.exc_text))
    if record.stack_info:
        record.stack_info = sanitize_http_text(str(record.stack_info))


class _ProtectedTransportFilter(logging.Filter):
    def filter(self, record):
        return not _protected.get()


class _SanitizeTransportFilter(logging.Filter):
    def filter(self, record):
        _sanitize_transport_record(record)
        return True


def configure_http_log_protection() -> None:
    """Explicitly install context-local and redacting filters on HTTP transport loggers."""
    for name in _HTTP_LOGGER_NAMES:
        logger = logging.getLogger(name)
        if not any(isinstance(existing, _ProtectedTransportFilter) for existing in logger.filters):
            logger.addFilter(_ProtectedTransportFilter())
        if not any(isinstance(existing, _SanitizeTransportFilter) for existing in logger.filters):
            logger.addFilter(_SanitizeTransportFilter())


# Install the explicit policy whenever the credential/transport boundary is imported.
configure_http_log_protection()


@contextmanager
def credential_http():
    token = _protected.set(True)
    try:
        yield
    finally:
        _protected.reset(token)
