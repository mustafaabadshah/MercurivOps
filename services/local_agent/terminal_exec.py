from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from pydantic import BaseModel, Field

from foundation.github import safe_text

MAX_OUTPUT_BYTES = 131072
COMMAND_SECRET = re.compile(
    r"""(?i)(?:\b[A-Z0-9_-]*(?:password|api[_-]?key|secret|token)['"]?\s*[:=]\s*\S|\bbearer\s+\S)"""
)

# The allowlist and argument checks catch mistakes; they are not a security boundary,
# because every allowed tool can run arbitrary code. Isolation is the container sandbox.
ALLOWED_EXECUTABLES = {"python", "pytest", "node", "npm", "git", "ruff"}
FORBIDDEN_ARG_TOKENS = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r")
FORBIDDEN_INLINE_FLAGS = {"-c", "-e", "--eval", "--exec"}
APPROVED_ENV_VARS = {
    "PYTHONDONTWRITEBYTECODE",
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "LANG",
    "LC_ALL",
    "PYTHONUTF8",
    "VIRTUAL_ENV",
}


class TerminalExecutionError(PermissionError):
    """Raised when a terminal command violates executable, argument, or boundary rules."""


class CommandRequest(BaseModel):
    executable: str
    args: list[str] = Field(default_factory=list, max_length=24)
    cwd: str
    timeout_seconds: int = Field(default=30, ge=1, le=120)
    max_output_bytes: int = Field(default=32768, ge=512, le=MAX_OUTPUT_BYTES)


def redact_command_text(value: str) -> str:
    if "PRIVATE KEY-----" in value:
        return "[redacted]"
    return "\n".join(
        line if safe_text(line) and not COMMAND_SECRET.search(line) else "[redacted]"
        for line in value.split("\n")
    )


def bound_command_output(stdout: str, stderr: str, limit: int) -> dict:
    stdout_bytes = redact_command_text(stdout).encode("utf-8")
    stderr_bytes = redact_command_text(stderr).encode("utf-8")
    # Reserve part of a shared budget for stderr when both streams are large.
    stdout_kept = stdout_bytes[:limit - min(len(stderr_bytes), limit // 2)]
    stderr_kept = stderr_bytes[:limit - len(stdout_kept)]
    return {
        "truncated": len(stdout_kept) + len(stderr_kept) < len(stdout_bytes) + len(stderr_bytes),
        "stdout": stdout_kept.decode("utf-8", errors="ignore"),
        "stderr": stderr_kept.decode("utf-8", errors="ignore"),
    }


def _safe_path_env() -> str:
    entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != "." and os.path.isabs(p)]
    return os.pathsep.join(entries)


def _scrubbed_subprocess_env() -> dict[str, str]:
    """Positive minimal environment allowlist — never inherit arbitrary secrets."""
    return {
        **{k: v for k, v in os.environ.items() if k.upper() in APPROVED_ENV_VARS},
        # A same-size fix made within a second of the failing run must not be judged by old bytecode.
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def _sandbox_command(req: CommandRequest, exe_name: str, root: Path, cwd: Path, image: str, name: str) -> list[str]:
    """Run with no network, no capabilities and only the execution workspace mounted."""
    docker = shutil.which("docker", path=_safe_path_env())
    if not docker:
        raise TerminalExecutionError("Docker is required for sandboxed commands.")
    workdir = "/work/" + cwd.relative_to(root).as_posix()
    return [
        docker, "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp",
        "--memory", "1g", "--cpus", "1", "--pids-limit", "256", "--env", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{root}:/work", "-w", workdir.removesuffix("/."), image, exe_name, *req.args,
    ]


def execute_governed_command(
    req: CommandRequest, *, allowed_root: str | Path, sandbox_image: str | None = None,
) -> dict:
    """Execute a structured allowlisted command inside an isolated execution workspace.

    Without ``sandbox_image`` the command runs on the host with the user's own rights.
    """
    exe_name = req.executable.strip().lower()
    if exe_name not in ALLOWED_EXECUTABLES:
        raise TerminalExecutionError(f"Executable '{req.executable}' is not in the M36 allowlist.")

    root_real = Path(os.path.realpath(allowed_root))
    cwd_real = Path(os.path.realpath(req.cwd))
    try:
        cwd_real.relative_to(root_real)
    except ValueError:
        raise TerminalExecutionError("Command working directory escapes execution workspace.") from None
    if not cwd_real.is_dir():
        raise TerminalExecutionError("Command working directory does not exist.")

    for arg in req.args:
        if any(tok in arg for tok in FORBIDDEN_ARG_TOKENS):
            raise TerminalExecutionError(f"Forbidden shell metacharacter in argument: {arg}")
        if arg.strip() in FORBIDDEN_INLINE_FLAGS:
            raise TerminalExecutionError(f"Inline code execution flag '{arg}' is prohibited in M36.")

    container = f"mvo-cmd-{secrets.token_hex(8)}"
    if sandbox_image:
        command = _sandbox_command(req, exe_name, root_real, cwd_real, sandbox_image, container)
    else:
        resolved_exe = shutil.which(exe_name, path=_safe_path_env())
        if not resolved_exe:
            raise TerminalExecutionError(f"Executable '{exe_name}' not found on system PATH.")
        command = [resolved_exe, *req.args]

    started_at = time.time()
    started = time.perf_counter()
    timed_out = False
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd_real),
            env=_scrubbed_subprocess_env(),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=req.timeout_seconds,
            shell=False,
            check=False,
        )
        exit_code = proc.returncode
        stdout_raw = proc.stdout or ""
        stderr_raw = proc.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = -1
        if sandbox_image:
            # Killing the CLI client does not stop the container it started.
            subprocess.run([command[0], "kill", container], capture_output=True, check=False, timeout=30)
        stdout_raw = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))
        stderr_raw = (exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")) + "\nTimed out."

    return {
        "executable": exe_name,
        "args": req.args,
        "isolation": "container" if sandbox_image else "none",
        "cwd": str(cwd_real),
        "started_at": started_at,
        "completed_at": time.time(),
        "exit_code": exit_code,
        "timed_out": timed_out,
        **bound_command_output(stdout_raw, stderr_raw, req.max_output_bytes),
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
    }
