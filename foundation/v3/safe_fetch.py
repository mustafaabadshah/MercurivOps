from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import socket
import xml.etree.ElementTree as ET
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpcore
import httpx
from pydantic import BaseModel, Field

ResearchErrorCode = Literal[
    "AUTHENTICATION_REQUIRED",
    "PROVIDER_UNAVAILABLE",
    "RATE_LIMITED",
    "UNSUPPORTED_CAPABILITY",
    "SOURCE_BLOCKED",
    "INVALID_REQUEST",
    "RETRIEVAL_FAILED",
]

ALLOWED_CONTENT_TYPES = (
    "text/html",
    "text/plain",
    "text/markdown",
    "application/json",
    "application/vnd.github+json",
    "application/xml",
    "text/xml",
)

SENSITIVE_QUERY_KEYS = {"token", "key", "api_key", "apikey", "secret", "password", "auth", "sig", "signature"}


class SafeFetchError(RuntimeError):
    """Typed error raised by the centralized safe network retrieval gateway."""

    def __init__(self, code: ResearchErrorCode, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after


class FetchResponse(BaseModel):
    url: str
    final_url: str
    status_code: int
    content_type: str
    etag: str | None = None
    last_modified: str | None = None
    body_text: str = ""
    sha256: str = ""
    truncated: bool = False
    not_modified: bool = False


class ExtractedDocument(BaseModel):
    source_url: str
    canonical_url: str | None = None
    content_type: str
    title: str = ""
    headings: list[str] = Field(default_factory=list)
    code_blocks: list[str] = Field(default_factory=list)
    version_indicators: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    last_modified: str | None = None
    main_text: str = ""
    untrusted_external_data: bool = True


def redact_url_for_logs(raw_url: str) -> str:
    parsed = urlsplit(raw_url)
    if not parsed.query:
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    parts = []
    for pair in parsed.query.split("&"):
        k, _, v = pair.partition("=")
        if k.lower() in SENSITIVE_QUERY_KEYS:
            parts.append(f"{k}=[REDACTED]")
        else:
            parts.append(f"{k}={v}" if _ else k)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "&".join(parts), ""))


def _is_public_ip(addr_str: str) -> bool:
    ip = ipaddress.ip_address(addr_str)
    candidates = [ip]
    if getattr(ip, "ipv4_mapped", None) is not None:
        candidates.append(ip.ipv4_mapped)
    for item in candidates:
        if (
            not item.is_global
            or item.is_private
            or item.is_loopback
            or item.is_link_local
            or item.is_multicast
            or item.is_reserved
            or item.is_unspecified
        ):
            return False
    return True


def validate_public_url(
    raw_url: str,
    *,
    allow_local_test_hosts: set[str] | None = None,
) -> tuple[str, int, list[str]]:
    """Validate URL scheme, credentials, hostname, and DNS resolution against SSRF."""
    cleaned = (raw_url or "").strip()
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"https", "http"}:
        raise SafeFetchError("INVALID_REQUEST", f"Unsupported URL scheme: {parsed.scheme or 'none'}")
    if parsed.scheme.lower() != "https" and not (
        allow_local_test_hosts and (parsed.hostname or "").lower() in allow_local_test_hosts
    ):
        raise SafeFetchError("SOURCE_BLOCKED", "Only HTTPS URLs are permitted for public research.")
    if parsed.username or parsed.password:
        raise SafeFetchError("INVALID_REQUEST", "Embedded credentials in URLs are forbidden.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise SafeFetchError("INVALID_REQUEST", "URL missing hostname.")
    if allow_local_test_hosts and host in allow_local_test_hosts:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        return host, port, ["127.0.0.1"]

    if host in {"localhost", "metadata.google.internal", "metadata"} or host.endswith(".local"):
        raise SafeFetchError("SOURCE_BLOCKED", f"Blocked local/metadata hostname: {host}")

    port = parsed.port or 443
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SafeFetchError("RETRIEVAL_FAILED", f"DNS resolution failed for {host}: {exc}") from None

    resolved_ips: list[str] = []
    for info in infos:
        ip_str = info[4][0]
        if not _is_public_ip(ip_str):
            raise SafeFetchError("SOURCE_BLOCKED", f"Host {host} resolved to non-public address.")
        if ip_str not in resolved_ips:
            resolved_ips.append(ip_str)
    if not resolved_ips:
        raise SafeFetchError("RETRIEVAL_FAILED", f"No addresses resolved for {host}.")
    return host, port, resolved_ips


class _PinnedDNSNetworkBackend(httpcore.SyncBackend):
    """Pins TCP connections to the already-validated public IP to prevent DNS-rebinding TOCTOU."""

    def __init__(self, pinned_ips: dict[str, str]) -> None:
        super().__init__()
        self.pinned_ips = pinned_ips

    def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None, socket_options=None):  # type: ignore[override]
        target_host = self.pinned_ips.get(host.lower(), host)
        return super().connect_tcp(
            target_host,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


class SafeFetchGateway:
    """Centralized, SSRF-hardened, size-bounded HTTP retrieval gateway."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 10.0,
        max_bytes: int = 512_000,
        max_redirects: int = 3,
        user_agent: str = "MercurivOps-Research/1.0 (+https://mercurivops.local)",
        allow_local_test_hosts: set[str] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.user_agent = user_agent
        self.allow_local_test_hosts = {h.lower() for h in (allow_local_test_hosts or set())}
        self.transport = transport

    def fetch(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        etag: str | None = None,
        last_modified: str | None = None,
        allowed_content_types: tuple[str, ...] = ALLOWED_CONTENT_TYPES,
        max_bytes_override: int | None = None,
        admit: Callable[[], None] | None = None,
        allow_compression: bool = True,
    ) -> FetchResponse:
        current_url = url.strip()
        req_headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        if headers:
            req_headers.update(headers)
        if not allow_compression:
            req_headers["Accept-Encoding"] = "identity"
        if etag:
            req_headers["If-None-Match"] = etag
        if last_modified:
            req_headers["If-Modified-Since"] = last_modified

        pinned_ips: dict[str, str] = {}
        active_transport = self.transport
        if active_transport is None:
            active_transport = httpx.HTTPTransport(verify=True, trust_env=False)
            if not hasattr(active_transport, "_pool") or not hasattr(active_transport._pool, "_network_backend"):
                active_transport.close()
                raise SafeFetchError("RETRIEVAL_FAILED", "HTTP transport cannot bind the validated destination.")
            active_transport._pool._network_backend = _PinnedDNSNetworkBackend(pinned_ips)

        with httpx.Client(
            timeout=self.timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=active_transport,
        ) as client:
            for _hop in range(self.max_redirects + 1):
                if admit:
                    admit()
                host, _port, resolved_ips = validate_public_url(
                    current_url, allow_local_test_hosts=self.allow_local_test_hosts
                )
                pinned_ips[host.lower()] = resolved_ips[0]
                try:
                    with client.stream("GET", current_url, headers=req_headers) as resp:
                        if resp.status_code in {301, 302, 303, 307, 308}:
                            loc = resp.headers.get("location")
                            if not loc:
                                raise SafeFetchError("RETRIEVAL_FAILED", "Redirect missing Location header.")
                            next_url = urljoin(current_url, loc)
                            # Strip sensitive auth headers when redirecting across origins
                            if urlsplit(next_url).netloc != urlsplit(current_url).netloc:
                                req_headers.pop("Authorization", None)
                            current_url = next_url
                            continue
                        if resp.status_code == 304:
                            return FetchResponse(
                                url=url,
                                final_url=current_url,
                                status_code=304,
                                content_type=resp.headers.get("content-type", "text/plain").split(";")[0].strip().lower(),
                                etag=resp.headers.get("etag"),
                                last_modified=resp.headers.get("last-modified"),
                                not_modified=True,
                            )
                        if resp.status_code == 401:
                            raise SafeFetchError("AUTHENTICATION_REQUIRED", f"401 from {redact_url_for_logs(current_url)}")
                        if resp.status_code == 403:
                            raise SafeFetchError("SOURCE_BLOCKED", f"403 from {redact_url_for_logs(current_url)}")
                        if resp.status_code == 429:
                            ra = resp.headers.get("retry-after")
                            ra_val = float(ra) if ra and ra.replace(".", "", 1).isdigit() else None
                            raise SafeFetchError(
                                "RATE_LIMITED",
                                f"429 rate-limited by {redact_url_for_logs(current_url)}",
                                retry_after=ra_val,
                            )
                        if resp.status_code >= 400:
                            raise SafeFetchError(
                                "RETRIEVAL_FAILED",
                                f"HTTP {resp.status_code} from {redact_url_for_logs(current_url)}",
                            )

                        ctype = resp.headers.get("content-type", "text/plain").split(";")[0].strip().lower()
                        if not allow_compression and resp.headers.get("content-encoding", "identity").strip().lower() != "identity":
                            raise SafeFetchError("SOURCE_BLOCKED", "Compressed content is not permitted for this bounded read.")
                        if ctype and not any(ctype == a or ctype.endswith("+json") or ctype.endswith("+xml") for a in allowed_content_types):
                            raise SafeFetchError("SOURCE_BLOCKED", f"Disallowed content-type: {ctype}")

                        buf = bytearray()
                        truncated = False
                        limit_bytes = min(max_bytes_override or self.max_bytes, 2_097_152)
                        for chunk in resp.iter_bytes(chunk_size=16384):
                            if admit:
                                admit()
                            remaining = limit_bytes - len(buf)
                            if remaining <= 0:
                                truncated = True
                                break
                            if len(chunk) > remaining:
                                buf.extend(chunk[:remaining])
                                truncated = True
                                break
                            buf.extend(chunk)

                        raw_bytes = bytes(buf)
                        text = raw_bytes.decode("utf-8", errors="replace")
                        return FetchResponse(
                            url=url,
                            final_url=current_url,
                            status_code=resp.status_code,
                            content_type=ctype or "text/plain",
                            etag=resp.headers.get("etag"),
                            last_modified=resp.headers.get("last-modified"),
                            body_text=text,
                            sha256=hashlib.sha256(raw_bytes).hexdigest(),
                            truncated=truncated,
                        )
                except httpx.TimeoutException:
                    raise SafeFetchError("PROVIDER_UNAVAILABLE", f"Timeout fetching {redact_url_for_logs(current_url)}") from None
                except httpx.HTTPError as exc:
                    raise SafeFetchError("RETRIEVAL_FAILED", f"HTTP transport error: {exc}") from None

        raise SafeFetchError("SOURCE_BLOCKED", f"Exceeded max_redirects={self.max_redirects}")


class _SafeHTMLTextExtractor(HTMLParser):
    SKIP_TAGS = frozenset({"script", "style", "noscript", "iframe", "nav", "footer", "aside", "svg"})
    HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4"})

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self._in_heading = False
        self._in_code = False
        self._buf_title: list[str] = []
        self._buf_heading: list[str] = []
        self._buf_code: list[str] = []
        self._text_parts: list[str] = []
        self.headings: list[str] = []
        self.code_blocks: list[str] = []
        self.links: list[str] = []
        self.canonical_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = True
        elif t in self.HEADING_TAGS:
            self._in_heading = True
            self._buf_heading = []
        elif t in {"pre", "code"}:
            self._in_code = True
            self._buf_code = []
        elif t == "link" and attr_map.get("rel", "").lower() == "canonical" and attr_map.get("href"):
            self.canonical_url = urljoin(self.base_url, attr_map["href"])
        elif t == "a" and attr_map.get("href") and len(self.links) < 25:
            href = attr_map["href"].strip()
            if href.startswith(("http://", "https://", "/")):
                self.links.append(urljoin(self.base_url, href))

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if t == "title":
            self._in_title = False
        elif t in self.HEADING_TAGS and self._in_heading:
            self._in_heading = False
            h = " ".join("".join(self._buf_heading).split())
            if h and len(self.headings) < 30:
                self.headings.append(h[:160])
        elif t in {"pre", "code"} and self._in_code:
            self._in_code = False
            code = "".join(self._buf_code).strip()
            if code and len(code) > 8 and len(self.code_blocks) < 12:
                self.code_blocks.append(code[:1200])

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self._buf_title.append(data)
        if self._in_heading:
            self._buf_heading.append(data)
        if self._in_code:
            self._buf_code.append(data)
        cleaned = " ".join(data.split())
        if cleaned:
            self._text_parts.append(cleaned)


def extract_safe_document(
    body_text: str,
    *,
    content_type: str,
    source_url: str,
    last_modified: str | None = None,
    max_text_chars: int = 12_000,
) -> ExtractedDocument:
    """Safely extract bounded, structured technical content from HTML/JSON/XML/Markdown/text."""
    ctype = (content_type or "text/plain").split(";")[0].strip().lower()
    version_re = re.compile(r"\bv?\d+\.\d+(?:\.\d+)?(?:-[a-zA-Z0-9.]+)?\b")

    if ctype == "text/html":
        parser = _SafeHTMLTextExtractor(source_url)
        parser.feed(body_text[:250_000])
        parser.close()
        main_text = html.unescape(" ".join(parser._text_parts))[:max_text_chars]
        versions = sorted(set(version_re.findall(main_text)))[:15]
        return ExtractedDocument(
            source_url=source_url,
            canonical_url=parser.canonical_url or source_url,
            content_type=ctype,
            title=" ".join("".join(parser._buf_title).split())[:200],
            headings=parser.headings,
            code_blocks=parser.code_blocks,
            version_indicators=versions,
            links=parser.links,
            last_modified=last_modified,
            main_text=main_text,
        )

    if ctype.endswith("json"):
        try:
            parsed = json.loads(body_text[:250_000])
            compact = json.dumps(parsed, indent=2)[:max_text_chars]
        except ValueError:
            compact = body_text[:max_text_chars]
        versions = sorted(set(version_re.findall(compact)))[:15]
        return ExtractedDocument(
            source_url=source_url,
            canonical_url=source_url,
            content_type=ctype,
            version_indicators=versions,
            last_modified=last_modified,
            main_text=compact,
        )

    if ctype in {"application/xml", "text/xml"} or ctype.endswith("+xml"):
        snippet = body_text[:250_000]
        if "<!doctype" in snippet.lower() or "<!entity" in snippet.lower():
            raise SafeFetchError("SOURCE_BLOCKED", "Unsafe XML DOCTYPE/ENTITY declaration rejected.")
        try:
            root = ET.fromstring(snippet)
            text = " ".join(t.strip() for t in root.itertext() if t and t.strip())[:max_text_chars]
        except ET.ParseError:
            text = ""
        return ExtractedDocument(
            source_url=source_url,
            canonical_url=source_url,
            content_type=ctype,
            last_modified=last_modified,
            main_text=text,
        )

    # Markdown or plain text
    clipped = body_text[:max_text_chars]
    headings = [m.group(1).strip()[:160] for m in re.finditer(r"^#{1,4}\s+(.+)$", clipped, re.M)][:30]
    code_blocks = [m.group(1).strip()[:1200] for m in re.finditer(r"```[a-zA-Z0-9_-]*\n(.*?)```", clipped, re.S)][:12]
    versions = sorted(set(version_re.findall(clipped)))[:15]
    return ExtractedDocument(
        source_url=source_url,
        canonical_url=source_url,
        content_type=ctype,
        headings=headings,
        code_blocks=code_blocks,
        version_indicators=versions,
        last_modified=last_modified,
        main_text=clipped,
    )
