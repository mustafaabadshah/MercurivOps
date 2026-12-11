"""Lightweight shared evaluation harness enforcing explicit case registration and zero default-PASS."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass
class EvaluationHarness:
    """Explicit case-to-validator registry that rejects duplicates and unhandled cases."""

    cases: list[str]
    _validators: dict[str, Callable[[], tuple[bool, str]]] = field(default_factory=dict)

    def register(self, case_id: str, fn: Callable[[], tuple[bool, str]]) -> None:
        if case_id in self._validators:
            raise ValueError(f"Duplicate evaluation case ID: {case_id}")
        if case_id not in self.cases:
            raise ValueError(f"Unknown evaluation case ID: {case_id}")
        self._validators[case_id] = fn

    def run(self) -> dict:
        missing = [c for c in self.cases if c not in self._validators]
        if missing:
            raise AssertionError(f"Unhandled evaluation cases (default-PASS prohibited): {missing}")
        rows = []
        passed = 0
        not_run = 0
        for cid in self.cases:
            ok, reason = self._validators[cid]()
            if reason.startswith("NOT RUN"):
                not_run += 1
                rows.append({"case": cid, "status": "NOT RUN", "passed": False, "reason": reason})
            elif ok:
                passed += 1
                rows.append({"case": cid, "status": "PASS", "passed": True, "reason": reason})
            else:
                rows.append({"case": cid, "status": "FAIL", "passed": False, "reason": reason})
        return {
            "total_cases": len(self.cases),
            "executed": len(self.cases) - not_run,
            "passed": passed,
            "not_run": not_run,
            "failed": len(self.cases) - not_run - passed,
            "default_pass_eliminated": True,
            "results": rows,
        }
