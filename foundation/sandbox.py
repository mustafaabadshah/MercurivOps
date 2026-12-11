import os
import subprocess
import sys
import tempfile
from pathlib import Path

from foundation.github import safe_text
from foundation.path_safety import repository_relative_path

SYNTAX_CHECK_ENV = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL"}


def _scrubbed_env():
    return {
        k: v
        for k, v in os.environ.items()
        if k.upper() in SYNTAX_CHECK_ENV
    }


def validate_in_sandbox(documents, proposed_files=None, timeout_seconds=15):
    """Materialize indexed files + proposed patches in an isolated temp dir and run syntax checks."""
    proposed_files = proposed_files or {}
    checks = []
    with tempfile.TemporaryDirectory(prefix="mercurivops-sbx-") as tmp:
        root = Path(tmp)
        for doc in documents:
            rel = repository_relative_path(doc.path)
            target = root.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(doc.text, encoding="utf-8", errors="replace")

        for rel_path, content in proposed_files.items():
            rel = repository_relative_path(rel_path)
            target = root.joinpath(*rel.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        py_files = [str(p) for p in root.rglob("*.py")][:30]
        if py_files:
            proc = subprocess.run(
                [sys.executable, "-I", "-m", "py_compile", *py_files],
                cwd=root,
                env=_scrubbed_env(),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
            )
            output = (proc.stdout + proc.stderr).strip()[:1000]
            checks.append({
                "check": "python_syntax",
                "passed": proc.returncode == 0,
                "exit_code": proc.returncode,
                "output": output if safe_text(output) else "[redacted]",
            })

        for rel_path, content in proposed_files.items():
            if rel_path.startswith(".github/workflows/") and rel_path.endswith((".yml", ".yaml")):
                has_jobs = "jobs:" in content and ("on:" in content or "'on':" in content)
                has_perms = "permissions:" in content
                checks.append({
                    "check": f"workflow_structure:{rel_path}",
                    "passed": has_jobs and has_perms,
                    "exit_code": 0 if (has_jobs and has_perms) else 1,
                    "output": "Valid workflow triggers, permissions, and jobs" if (has_jobs and has_perms) else "Missing permissions or jobs block",
                })

        if not checks:
            checks.append({
                "check": "sandbox_materialization",
                "passed": True,
                "exit_code": 0,
                "output": f"Materialized {len(list(root.rglob('*')))} isolated paths with scrubbed environment.",
            })

    all_passed = all(c["passed"] for c in checks)
    return {
        "isolated": True,
        "isolation": "temporary_directory",
        "executed_tests": 0,
        "env_scrubbed": True,
        "verdict": "PASS" if all_passed else "FAIL",
        "checks": checks,
    }
