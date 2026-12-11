from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


def _dir_hashes(root: str | Path) -> dict[str, str]:
    root_p = Path(root)
    out: dict[str, str] = {}
    if not root_p.is_dir():
        return out
    for p in root_p.rglob("*"):
        if p.is_file() and ".git" not in p.parts:
            out[p.relative_to(root_p).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def verify_engineering_outcome(
    *,
    approved_files: set[str],
    actual_changed_files: list[str],
    command_result: dict[str, Any] | None = None,
    expect_tests_run: bool = False,
    source_root: str | Path | None = None,
    expected_source_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Deterministically verify patch scope, test execution, and original source preservation."""
    reasons: list[str] = []

    unexpected = [f for f in actual_changed_files if f not in approved_files]
    if unexpected:
        reasons.append(f"Unexpected files modified outside approved scope: {unexpected}")

    if command_result is not None:
        if command_result.get("timed_out"):
            reasons.append("Validation command timed out.")
        if int(command_result.get("exit_code", -1)) != 0:
            reasons.append(f"Validation command failed with exit_code={command_result.get('exit_code')}.")
        if expect_tests_run:
            combined = f"{command_result.get('stdout', '')}\n{command_result.get('stderr', '')}".lower()
            if "collected 0 items" in combined or "no tests ran" in combined:
                reasons.append("Test command exited 0 but ran zero tests.")

    original_preserved = True
    if source_root is not None and expected_source_hashes is not None:
        current = _dir_hashes(source_root)
        if current != expected_source_hashes:
            original_preserved = False
            reasons.append("Original source directory was modified.")

    return {
        "verified": len(reasons) == 0,
        "verdict": "PASS" if len(reasons) == 0 else "FAIL",
        "original_preserved": original_preserved,
        "reasons": reasons,
    }
