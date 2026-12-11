from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from typing import Any

# Strict allowlist of non-mutating developer tool version probes.
ALLOWED_TOOL_PROBES: dict[str, tuple[str, ...]] = {
    "python": ("--version",),
    "node": ("--version",),
    "npm": ("--version",),
    "git": ("--version",),
    "docker": ("--version",),
    "kubectl": ("version", "--client", "--output=yaml"),
    "helm": ("version", "--short"),
    "tofu": ("version",),
    "terraform": ("version",),
    "ansible": ("--version",),
    "ssh": ("-V",),
}


def _safe_path_env() -> str:
    entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != "." and os.path.isabs(p)]
    return os.pathsep.join(entries)


def _probe_tool(name: str, args: tuple[str, ...]) -> dict[str, Any]:
    exe = shutil.which(name, path=_safe_path_env())
    now_ts = int(time.time())
    if not exe:
        return {
            "tool": name,
            "status": "NOT_INSTALLED",
            "version": None,
            "checked_at": now_ts,
        }
    try:
        proc = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
            cwd=os.path.dirname(exe) or None,
        )
        raw = (proc.stdout or proc.stderr or "").strip().splitlines()
        first_line = raw[0][:120] if raw else ""
        return {
            "tool": name,
            "status": "AVAILABLE" if proc.returncode == 0 else "DETECTION_FAILED",
            "version": first_line or None,
            "checked_at": now_ts,
        }
    except (OSError, subprocess.TimeoutExpired):
        return {
            "tool": name,
            "status": "DETECTION_FAILED",
            "version": None,
            "checked_at": now_ts,
        }


def collect_environment_inventory(*, include_tools: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Collect safe, non-sensitive developer environment and allowlisted tool inventory."""
    targets = include_tools or tuple(ALLOWED_TOOL_PROBES.keys())
    tools_out = []
    for name in targets:
        if name not in ALLOWED_TOOL_PROBES:
            tools_out.append({"tool": name, "status": "UNSUPPORTED", "version": None, "checked_at": int(time.time())})
            continue
        tools_out.append(_probe_tool(name, ALLOWED_TOOL_PROBES[name]))

    disk = shutil.disk_usage(os.path.abspath(os.sep))
    return {
        "os": platform.system().lower(),
        "arch": platform.machine(),
        "cpu_count": os.cpu_count() or 1,
        "disk_free_gb": round(disk.free / (1024**3), 2),
        "tools": tools_out,
        "collected_at": int(time.time()),
    }
