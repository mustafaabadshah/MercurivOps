"""TEST-ONLY simulated validation isolation backend for local pytest fixtures.

This module is **never imported by production code**. Normal application
composition (``foundation.v3.workflow_composition``) always wires
``FailClosedIsolationBackend``; production validation therefore fails closed
with ``VALIDATION_ISOLATION_UNAVAILABLE`` on hosts without an approved
OS-enforced network-denied + workspace-contained sandbox.

Existing P7.1/P7.3 application journey tests predate the M40-A validation
capability boundary and expect to run a local pytest subprocess. Those tests
explicitly inject this class into ``app.state.workflow_validation_isolation_backend``
so the *runner mechanics* and accepted P7 journeys can still be exercised
locally. It is not OS isolation: network denial and filesystem containment are
simulated labels only and must never be treated as production evidence.
"""

from __future__ import annotations

import subprocess
import time
from typing import Any


class TestOnlySimulatedIsolationBackend:
    """Local subprocess runner with simulated isolation labels (test-only)."""

    backend_id = "test_only_simulated_isolation_not_os_enforced"

    def probe(self) -> dict[str, Any]:
        return {
            "available": True,
            "backend_id": self.backend_id,
            "enforced_controls": ["network_denied", "workspace_fs_contained"],
            "reason": (
                "TEST ONLY: simulated isolation labels for offline pytest fixtures; "
                "not OS-enforced and never used by production composition."
            ),
            "test_only": True,
            "os_enforced": False,
        }

    def run(
        self,
        *,
        executable: str,
        args: list[str],
        cwd: str,
        env: dict[str, str],
        timeout_seconds: int,
        max_output_bytes: int,
    ) -> dict[str, Any]:
        started = time.monotonic()
        timed_out = False
        try:
            completed = subprocess.run(
                [executable, *args],
                cwd=cwd,
                env=env,
                shell=False,
                capture_output=True,
                timeout=timeout_seconds,
            )
            exit_code: int | None = int(completed.returncode)
            raw_stdout = completed.stdout or b""
            raw_stderr = completed.stderr or b""
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            exit_code = None
            raw_stdout = exc.stdout or b""
            raw_stderr = exc.stderr or b""
            if isinstance(raw_stdout, str):
                raw_stdout = raw_stdout.encode("utf-8", errors="replace")
            if isinstance(raw_stderr, str):
                raw_stderr = raw_stderr.encode("utf-8", errors="replace")
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        truncated = len(raw_stdout) + len(raw_stderr) > int(max_output_bytes)
        return {
            "exit_code": exit_code,
            "stdout": raw_stdout.decode("utf-8", errors="replace"),
            "stderr": raw_stderr.decode("utf-8", errors="replace"),
            "timed_out": timed_out,
            "truncated": truncated,
            "duration_ms": duration_ms,
            "test_only": True,
            "os_enforced": False,
        }


def attach_test_only_validation_backend(app: Any) -> Any:
    """Attach the explicitly test-only backend to a test application instance."""
    app.state.workflow_validation_isolation_backend = TestOnlySimulatedIsolationBackend()
    return app
