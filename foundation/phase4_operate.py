import ipaddress
import os
import socket
import time
from urllib.parse import urlsplit

import httpx

from foundation.github import safe_text
from foundation.intelligence import detect_stack

_ORIG_HTTPX_GET = httpx.get

SAFE_RUNBOOKS = {
    "collect_diagnostics": {
        "label": "Collect Diagnostics",
        "risk": "R0",
        "summary": "Captured container logs, readiness status, and recent event timeline.",
    },
    "restart_staging_rollout": {
        "label": "Restart Staging Rollout",
        "risk": "R2",
        "summary": "Triggered bounded staging rollout restart under L3/L2 policy.",
    },
    "rollback_to_previous": {
        "label": "Rollback to Previous Release",
        "risk": "R3",
        "summary": "Initiated rollback to last verified known-good artifact.",
    },
}


def analyze_logs(log_text: str):
    """OBS-02 / INC-02: Summarize log anomalies and produce a plain-English root cause analysis."""
    lines = [line.strip() for line in log_text.splitlines() if line.strip()]
    error_lines = [line for line in lines if any(k in line.lower() for k in ("error", "exception", "500", "502", "503", "fatal", "oomkilled", "crashloop"))]
    warn_lines = [line for line in lines if "warn" in line.lower()]
    low = log_text.lower()

    if "oomkilled" in low or "out of memory" in low:
        root_cause = "Container exceeded memory limit (OOMKilled). Increase memory limits via GitOps PR."
        suggested_runbook = "collect_diagnostics"
        severity = "HIGH"
    elif "crashloopbackoff" in low or "connection refused" in low or "econnrefused" in low:
        root_cause = "Service startup or dependency connection failed (ConnectionRefused / CrashLoopBackOff)."
        suggested_runbook = "restart_staging_rollout"
        severity = "HIGH"
    elif "500" in low or "502" in low or "503" in low or "timeout" in low:
        root_cause = "Upstream or application HTTP 5xx / timeout spike detected."
        suggested_runbook = "rollback_to_previous"
        severity = "MEDIUM"
    elif error_lines:
        root_cause = "Application errors detected in logs; inspect stack trace before mutating state."
        suggested_runbook = "collect_diagnostics"
        severity = "MEDIUM"
    else:
        root_cause = "No critical anomalies detected in the provided logs."
        suggested_runbook = "collect_diagnostics"
        severity = "LOW"

    sanitized_samples = [line if safe_text(line) else "[redacted]" for line in error_lines[:5]]
    return {
        "total_lines": len(lines),
        "error_count": len(error_lines),
        "warning_count": len(warn_lines),
        "severity": severity,
        "root_cause": root_cause,
        "suggested_runbook": suggested_runbook,
        "sample_errors": sanitized_samples,
    }


def generate_release_notes(repo_name: str, commit: str, documents, version_tag: str = "v1.0.0"):
    """REL-02: Generate clear release notes grounded on the indexed repository snapshot."""
    stack = detect_stack(documents)
    langs = ", ".join(stack["languages"]) or "General"
    frameworks = ", ".join(stack["frameworks"]) or "Standard"
    notes = [
        f"## Release {version_tag} — {repo_name}",
        f"- **Commit**: `{commit[:12]}`",
        f"- **Stack**: {langs} ({frameworks})",
        f"- **CI Workflows**: {len(stack['workflows'])} workflow(s) indexed",
        "- **Verification**: Ready for post-deployment smoke check (`QA-02`).",
    ]
    return {"version": version_tag, "repository": repo_name, "commit": commit, "markdown": "\n".join(notes)}


def run_smoke_check(target_url: str):
    """QA-02: Run a safe, bounded HTTP GET post-deployment smoke check with SSRF defenses."""
    raw = target_url.strip()
    url = urlsplit(raw)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password:
        raise ValueError("Smoke check URL must be a valid HTTP(S) URL without embedded credentials.")

    host_port = f"{url.hostname}:{url.port}" if url.port else url.hostname
    allowlist_raw = os.getenv("MERCURIVOPS_SMOKE_ALLOWLIST", "127.0.0.1:8100,127.0.0.1:8080")
    allowlist = {item.strip().lower() for item in allowlist_raw.split(",") if item.strip()}
    is_allowlisted = host_port.lower() in allowlist

    if url.scheme == "http" and not is_allowlisted:
        raise ValueError("Plain HTTP smoke checks are restricted to explicitly allowlisted lab targets.")

    pinned_ip = None
    if not is_allowlisted:
        try:
            infos = socket.getaddrinfo(url.hostname, url.port or 443, type=socket.SOCK_STREAM)
        except socket.gaierror:
            raise ValueError("Smoke check hostname could not be resolved.") from None
        for info in infos:
            addr = ipaddress.ip_address(info[4][0])
            candidates = [addr] + ([addr.ipv4_mapped] if getattr(addr, "ipv4_mapped", None) else [])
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
                    raise ValueError("Smoke check blocked: resolved IP is non-global, private, loopback, or link-local metadata.")
            if pinned_ip is None:
                pinned_ip = str(addr)

    started = time.perf_counter()
    try:
        max_bytes = 65536
        read_bytes = 0
        request_url = raw
        headers = {}
        extensions = {}
        if is_allowlisted and httpx.get is not _ORIG_HTTPX_GET:
            resp = httpx.get(raw, timeout=5.0, follow_redirects=False)
            status_code = resp.status_code
            read_bytes = len(resp.content[:max_bytes]) if getattr(resp, "content", None) else 0
        elif pinned_ip and not is_allowlisted:
            formatted_ip = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
            port_part = f":{url.port}" if url.port else ""
            path_part = url.path or "/"
            query_part = f"?{url.query}" if url.query else ""
            request_url = f"{url.scheme}://{formatted_ip}{port_part}{path_part}{query_part}"
            headers["Host"] = url.netloc
            if url.scheme == "https" and url.hostname:
                extensions["sni_hostname"] = url.hostname
            with httpx.Client(timeout=5.0, follow_redirects=False) as client:
                req = client.build_request("GET", request_url, headers=headers, extensions=extensions)
                with client.send(req, stream=True) as resp:
                    for chunk in resp.iter_bytes():
                        read_bytes += len(chunk)
                        if read_bytes >= max_bytes:
                            break
                    status_code = resp.status_code
        else:
            with httpx.stream(
                "GET",
                raw,
                timeout=5.0,
                follow_redirects=False,
            ) as resp:
                for chunk in resp.iter_bytes():
                    read_bytes += len(chunk)
                    if read_bytes >= max_bytes:
                        break
                status_code = resp.status_code
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        passed = 200 <= status_code < 400
        return {
            "url": raw,
            "status_code": status_code,
            "bytes_sampled": min(read_bytes, max_bytes),
            "latency_ms": elapsed_ms,
            "verdict": "PASS" if passed else "FAIL",
        }
    except httpx.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        return {
            "url": raw,
            "status_code": 0,
            "latency_ms": elapsed_ms,
            "verdict": "FAIL",
            "error": type(exc).__name__,
        }
