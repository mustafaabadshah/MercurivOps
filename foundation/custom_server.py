"""A model server the workspace owner names by its address. It speaks the OpenAI API.

The address comes from a person, so every call here refuses redirects, limits what it reads and never sends
a key anywhere but the address it was given for.
"""

import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit, urlunsplit

import httpx

from foundation import models
from foundation.persistence import persistence_mode
from foundation.v3.safe_fetch import SafeFetchError, validate_public_url

# Some servers put brackets and spaces in model names, such as "paranine/gpt-oss-120b(high)".
MODEL_ID = re.compile(r"[A-Za-z0-9_./:@+() -]{1,200}")
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
PARANINE = "sovereign.paranine.com"
MAX_BYTES = 1_000_000
TRANSPORT = None  # tests put a fake server here


class ServerError(ValueError):
    """A message in plain words that is safe to show."""


def valid_model_id(value):
    return isinstance(value, str) and value == value.strip() and bool(MODEL_ID.fullmatch(value))


def local(base):
    return (urlsplit(base).hostname or "").lower() in LOOPBACK


def _addresses(host, port):
    return {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}


def _check(base):
    url = urlsplit(base)
    host = (url.hostname or "").lower()
    if persistence_mode() == "production":
        try:
            validate_public_url(base)
        except SafeFetchError:
            raise ServerError("Only a public https server can be used here.") from None
        return
    if host in LOOPBACK:
        return
    blocked = ServerError("That address is not allowed for a model server.")
    if host in {"metadata", "metadata.google.internal"}:
        raise blocked
    try:
        found = _addresses(host, url.port or 443)
    except (OSError, UnicodeError):
        raise ServerError(f"Could not find the server {host}. Check the address.") from None
    for item in found:
        ip = ipaddress.ip_address(item.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        # Link-local holds cloud machine credentials.
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise blocked


def normalize_address(raw):
    """"models.example.com/" becomes "https://models.example.com/v1", after the safety checks."""
    text = (raw or "").strip()
    if not text:
        raise ServerError("Enter the server address.")
    if "://" not in text:
        host = text.split("/")[0].split(":")[0].lower()
        text = ("http://" if host in LOOPBACK else "https://") + text
    try:
        url = urlsplit(text)
        _ = url.port
    except ValueError:
        raise ServerError("That is not a valid server address.") from None
    if url.scheme not in {"https", "http"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ServerError("Enter a plain server address, such as https://models.example.com/v1, "
                          "without a password or a '?'.")
    if url.scheme == "http" and (url.hostname.lower() not in LOOPBACK or persistence_mode() == "production"):
        raise ServerError("The address must start with https://. Plain http is only for a server on this computer.")
    path = url.path.rstrip("/").removesuffix("/chat/completions").removesuffix("/models")
    base = urlunsplit((url.scheme, url.netloc, path or "/v1", "", ""))
    _check(base)
    return base


def adapter(base, *, tools=False):
    """The server as a model provider. It has no environment names, so no server key can reach it."""
    return models.Provider(
        "Your own server", base + "/chat/completions", "", "", requires_key=not local(base),
        capabilities=("streaming", "custom", *(("tools",) if tools else ())), timeout=120,
    )


def _call(method, url, key, *, body=None, timeout=15.0):
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(follow_redirects=False, timeout=timeout, transport=TRANSPORT) as client:
            with client.stream(method, url, headers=headers, json=body) as response:
                data = bytearray()
                for chunk in response.iter_bytes():
                    data += chunk
                    if len(data) > MAX_BYTES:
                        raise ServerError("The server's reply is too large.")
                return response.status_code, bytes(data)
    except httpx.HTTPError:
        raise ServerError("The server did not answer. Check the address and try again.") from None


def _explain(status):
    """Words for a failed answer. The server's own text is not repeated."""
    if 300 <= status < 400:
        return "The server redirected to another address, so nothing more was sent. Use its final address."
    return {
        401: "The server rejected the API key.",
        402: "The server says there is no credit left. Add credit with your provider and try again.",
        403: "This key may not use that model.",
        404: "Nothing was found there. Use the address from the server's API documentation.",
        429: "The server is limiting requests. Wait a minute and try again.",
    }.get(status, f"The server answered HTTP {status}.")


def _paranine_details(base):
    """Paranine publishes, without a key, what each model is for. Missing details change nothing."""
    url = urlsplit(base)
    if (url.hostname or "").lower() != PARANINE:
        return {}
    try:
        status, raw = _call("GET", f"https://{PARANINE}/api/public/models", None)
        return {item["model"]: item for item in json.loads(raw)["models"]} if status == 200 else {}
    except (ServerError, ValueError, KeyError, TypeError):
        return {}


def _money(value):
    return f"{float(value):,.0f}" if float(value) >= 10 else f"{float(value):g}"


def _describe(model_id, extra):
    price = region = None
    try:
        price = (f"Rs {_money(extra['input_price_pkr_per_million'])} in, "
                 f"Rs {_money(extra['output_price_pkr_per_million'])} out per 1M tokens")
    except (KeyError, TypeError, ValueError):
        pass
    pool = extra.get("pool")
    if isinstance(pool, list):
        region = "Runs in Pakistan" if "pk" in pool else "Runs outside Pakistan"
    tools = extra.get("supports_tools")
    return {"id": model_id, "tools": tools if isinstance(tools, bool) else None, "price": price, "region": region}


def list_models(base, key):
    status, raw = _call("GET", base + "/models", key)
    if status != 200:
        raise ServerError(_explain(status))
    try:
        found = [item.get("id") for item in json.loads(raw)["data"]]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ServerError("That address did not answer like an OpenAI-compatible server. "
                          "The address usually ends in /v1.") from None
    details = _paranine_details(base)
    rows = [_describe(item, details.get(item, {})) for item in sorted({i for i in found if valid_model_id(i)}, key=str.lower)
            # Models that only read documents or make embeddings cannot hold a chat.
            if details.get(item, {}).get("kind") in (None, "chat")]
    if not rows:
        raise ServerError("The server lists no chat models for this key.")
    return rows[:500]


def check_model(base, key, model):
    """One tiny real request. True when the model used a tool, which the agent steps need."""
    if not valid_model_id(model):
        raise ServerError("Choose a model from the list.")
    url = base + "/chat/completions"
    ready = {"type": "function", "function": {"name": "report_ready", "description": "Report that you are ready.",
                                              "parameters": {"type": "object", "properties": {}}}}
    ask = {"model": model, "max_tokens": 1024,
           "messages": [{"role": "user", "content": "Call the report_ready tool now."}]}
    status, raw = _call("POST", url, key, body={**ask, "tools": [ready]}, timeout=90.0)
    refused = status == 400
    if refused:  # some models refuse any request that carries tools
        status, raw = _call("POST", url, key, timeout=90.0,
                            body={**ask, "messages": [{"role": "user", "content": "Reply with the word ready."}]})
    if status != 200:
        raise ServerError(_explain(status))
    try:
        message = json.loads(raw)["choices"][0]["message"]
        return not refused and bool(message.get("tool_calls"))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        raise ServerError("The model did not answer like an OpenAI-compatible server.") from None
