"""Safe, deterministic local .env loader for development runs (WP-E).

Invariants:
- Never loads in production mode unless explicitly overridden.
- Never loads during pytest runs so offline tests remain isolated.
- Resolves ``.env`` strictly from the repository root (never arbitrary cwd).
- Never overwrites explicitly supplied process environment variables.
- Never prints, logs, or returns secret values (key names only).
"""
from __future__ import annotations

import os
import sys
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _parse_env_line(raw: str) -> tuple[str, str] | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if line.startswith("export "):
        line = line[7:].strip()
    if "=" not in line:
        return None
    key, value = line.split("=", 1)
    key = key.strip()
    if not key or not all(ch.isalnum() or ch == "_" for ch in key):
        return None
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return key, value


def dotenv_key_presence(key: str, *, repo_root: Path | None = None) -> bool:
    """Return True if ``key`` is assigned a non-empty value in repo-root ``.env`` (never returns value)."""
    env_path = (repo_root or REPO_ROOT) / ".env"
    if not env_path.is_file():
        return False
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            parsed = _parse_env_line(raw)
            if parsed and parsed[0] == key:
                return bool(parsed[1].strip())
    except OSError:
        return False
    return False


def load_local_env(
    repo_root: Path | None = None,
    *,
    env: MutableMapping[str, str] | None = None,
    allow_in_production: bool = False,
    allow_in_tests: bool = False,
    require_explicit_managed_mode_for_composio: bool = False,
) -> dict[str, Any]:
    """Load repo-root ``.env`` into ``env`` (default ``os.environ``) without overwriting existing vars."""
    target = os.environ if env is None else env
    mode = str(target.get("MERCURIVOPS_PERSISTENCE_MODE", "development") or "development").strip().lower()
    if mode == "production" and not allow_in_production:
        return {"loaded": False, "reason": "skipped_in_production", "loaded_keys": []}
    if not allow_in_tests and (target.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules):
        return {"loaded": False, "reason": "skipped_in_test", "loaded_keys": []}

    env_path = (repo_root or REPO_ROOT) / ".env"
    if not env_path.is_file():
        return {"loaded": False, "reason": "dotenv_not_found", "loaded_keys": []}

    parsed_entries: list[tuple[str, str]] = []
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            parsed = _parse_env_line(raw)
            if parsed is not None:
                parsed_entries.append(parsed)
    except OSError:
        return {"loaded": False, "reason": "dotenv_read_error", "loaded_keys": []}

    explicit_managed_mode = bool(
        str(target.get("MERCURIVOPS_MANAGED_EXECUTION_MODE", "") or "").strip()
        or any(k == "MERCURIVOPS_MANAGED_EXECUTION_MODE" and v.strip() for k, v in parsed_entries)
    )
    loaded_keys: list[str] = []
    skipped_opt_in: list[str] = []
    for key, value in parsed_entries:
        # Optionally keep COMPOSIO_API_KEY opt-in unless managed execution mode is explicitly configured,
        # so dev startup never silently triggers the live_execution direct_execution_blocked guard.
        if require_explicit_managed_mode_for_composio and key == "COMPOSIO_API_KEY" and not explicit_managed_mode:
            skipped_opt_in.append(key)
            continue
        # Explicit process environment always takes precedence (even if empty string).
        if key in target:
            continue
        target[key] = value
        loaded_keys.append(key)

    return {
        "loaded": bool(loaded_keys),
        "reason": "loaded" if loaded_keys else "no_new_keys",
        "loaded_keys": sorted(loaded_keys),
        "skipped_opt_in_keys": sorted(skipped_opt_in),
        "loaded_count": len(loaded_keys),
    }
