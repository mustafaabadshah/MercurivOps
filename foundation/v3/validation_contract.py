"""Bounded validation capability contract for M40-A.

This module replaces free-form/hardcoded validation commands with a server-owned
structured capability boundary:

* trusted tool IDs resolve to canonical executable paths (no PATH lookup, no
  user-supplied executables, symlink/reparse checks);
* fixed typed argument schemas (no shell strings, no inline execution flags, no
  shell metacharacters, always ``shell=False``);
* workspace-contained filesystem scope (relative paths only, no traversal or
  symlink escapes, cwd must remain inside the isolated workspace);
* minimal deterministic environment scrubbed of credentials, proxies, and
  unrelated inherited variables;
* no network access and OS-enforced filesystem containment, provided by an
  explicit isolation backend.

If no approved isolation backend can prove both network denial and workspace
filesystem containment in the current environment, the runner **fails closed**
and never spawns the command. It does not silently fall back to an unsandboxed
``subprocess`` call.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from foundation.github import safe_text
from foundation.path_safety import repository_relative_path

VALIDATION_CONTRACT_SCHEMA = "m40a.validation.v1"
MAX_ARGS = 12
MAX_TIMEOUT_SECONDS = 120
MAX_OUTPUT_BYTES = 131_072
FORBIDDEN_ARG_TOKENS = (";", "&&", "||", "|", ">", "<", "`", "$(", "\n", "\r", "\0")
FORBIDDEN_ARG_FLAGS = {"-c", "-e", "--eval", "--exec", "-m"}  # -m is fixed in base_args only
SECRET_LINE = re.compile(
    r"""(?i)(?:\b[A-Z0-9_-]*(?:password|api[_-]?key|secret|token|credential)['"]?\s*[:=]\s*\S|"""
    r"""\bbearer\s+\S|\bgh[pousr]_[A-Za-z0-9_]{8,}|\bca_[A-Za-z0-9_]{4,})"""
)
# Positive minimal environment allowlist for child processes. No PATH, no
# proxies, no host credentials, no PYTHONPATH/PYTHONSTARTUP/PYTHONHOME.
APPROVED_ENV_KEYS = frozenset(
    {
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "PYTHONNOUSERSITE",
        "NUMBER_OF_PROCESSORS",
    }
)
_FORBIDDEN_ENV_FRAGMENTS = ("KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL", "PROXY", "AUTH")


class ValidationContractError(PermissionError):
    """A validation invocation violated the capability contract (fail closed)."""

    def __init__(self, message: str, *, code: str = "VALIDATION_CONTRACT_VIOLATION") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ValidationIsolationUnavailable(RuntimeError):
    """No approved isolation backend can enforce network denial + containment."""

    code = "VALIDATION_ISOLATION_UNAVAILABLE"


@dataclass(frozen=True)
class ToolArgumentSchema:
    allowed_flags: tuple[str, ...] = ()
    allow_workspace_paths: bool = False
    max_positionals: int = 0
    max_args: int = MAX_ARGS


@dataclass(frozen=True)
class TrustedTool:
    tool_id: str
    executable_id: str
    executable_path: str
    base_args: tuple[str, ...]
    schema: ToolArgumentSchema
    timeout_seconds: int = 60
    max_output_bytes: int = 32_768
    require_network_isolation: bool = True


@dataclass(frozen=True)
class ValidationContract:
    contract_revision: str
    tools: dict[str, TrustedTool]
    default_tool_id: str
    schema_version: str = VALIDATION_CONTRACT_SCHEMA

    def tool(self, tool_id: str) -> TrustedTool:
        tool = self.tools.get(tool_id)
        if tool is None:
            raise ValidationContractError(
                f"Validation tool '{tool_id}' is not in the trusted tool registry.",
                code="VALIDATION_TOOL_NOT_ALLOWED",
            )
        return tool

    def public_summary(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "contract_revision": self.contract_revision,
            "default_tool_id": self.default_tool_id,
            "tools": sorted(self.tools),
            "network_isolation_required": True,
            "shell_allowed": False,
        }


class ValidationIsolationBackend(Protocol):
    """OS-enforced isolation contract.

    ``probe`` must return ``{"available": bool, "backend_id": str,
    "enforced_controls": [...], "reason": str}``. ``run`` may only be called
    when ``probe()["available"]`` is true and must enforce both network denial
    and workspace-contained filesystem access for the child process.
    """

    def probe(self) -> dict[str, Any]: ...

    def run(
        self,
        *,
        executable: str,
        args: list[str],
        cwd: str,
        env: dict[str, str],
        timeout_seconds: int,
        max_output_bytes: int,
    ) -> dict[str, Any]: ...


class FailClosedIsolationBackend:
    """Default backend when no OS-enforced offline sandbox is configured."""

    backend_id = "fail_closed_unconfigured"

    def __init__(self, reason: str | None = None) -> None:
        self._reason = reason or (
            "No approved OS-enforced offline validation sandbox is configured on this host. "
            "Network denial and workspace filesystem containment cannot be guaranteed; "
            "validation command execution fails closed."
        )

    def probe(self) -> dict[str, Any]:
        return {
            "available": False,
            "backend_id": self.backend_id,
            "enforced_controls": [],
            "reason": self._reason,
        }

    def run(self, **_kwargs: Any) -> dict[str, Any]:
        raise ValidationIsolationUnavailable(self._reason)


class ValidationInvocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_id: str = Field(min_length=1, max_length=64)
    args: list[str] = Field(default_factory=list, max_length=MAX_ARGS)

    @field_validator("args")
    @classmethod
    def _bounded_arg_strings(cls, value: list[str]) -> list[str]:
        for item in value:
            if not isinstance(item, str) or len(item) > 400:
                raise ValueError("Validation arguments must be bounded strings.")
        return value


class ValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = VALIDATION_CONTRACT_SCHEMA
    status: str
    executed: bool
    code: str | None = None
    message: str | None = None
    tool_id: str | None = None
    tool_identity: dict[str, Any] = Field(default_factory=dict)
    arguments: list[str] = Field(default_factory=list)
    cwd_scope: str | None = None
    contract_revision: str | None = None
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    timed_out: bool = False
    duration_ms: float | None = None
    isolation: dict[str, Any] = Field(default_factory=dict)
    result_digest: str = ""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_link_or_reparse(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _contains_link_escape(root: Path, candidate: Path) -> bool:
    try:
        rel = candidate.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in rel.parts:
        current = current / part
        if _is_link_or_reparse(current):
            return True
    return False


def resolve_workspace_path(workspace_root: str | Path, raw_path: str) -> tuple[Path, str]:
    """Resolve a portable repository-relative path strictly inside the workspace."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValidationContractError("Validation path must be a non-empty string.", code="VALIDATION_PATH_REJECTED")
    if any(token in raw_path for token in ("\0", "\\", ":")):
        raise ValidationContractError(
            "Validation path contains forbidden characters.", code="VALIDATION_PATH_REJECTED"
        )
    try:
        rel = repository_relative_path(raw_path)
    except ValueError as exc:
        raise ValidationContractError(str(exc), code="VALIDATION_PATH_REJECTED") from None
    if rel.parts and rel.parts[0] == ".git":
        raise ValidationContractError("Validation path cannot target .git.", code="VALIDATION_PATH_REJECTED")
    root = Path(os.path.realpath(workspace_root))
    if not root.is_dir():
        raise ValidationContractError("Validation workspace does not exist.", code="VALIDATION_WORKSPACE_INVALID")
    candidate = root.joinpath(*rel.parts)
    if _contains_link_escape(root, candidate):
        raise ValidationContractError(
            "Validation path traverses a symlink or reparse point.", code="VALIDATION_PATH_ESCAPE"
        )
    try:
        resolved = Path(os.path.realpath(candidate))
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise ValidationContractError(
            "Validation path escapes the isolated workspace.", code="VALIDATION_PATH_ESCAPE"
        ) from None
    return root, rel.as_posix()


def _validate_argument(
    raw: Any, tool: TrustedTool, workspace_root: Path | None = None
) -> tuple[str, Path | None]:
    if not isinstance(raw, str) or not raw or len(raw) > 400:
        raise ValidationContractError("Validation arguments must be bounded strings.", code="VALIDATION_ARG_REJECTED")
    if raw.strip() != raw:
        raise ValidationContractError("Validation arguments cannot have leading/trailing whitespace.", code="VALIDATION_ARG_REJECTED")
    if any(token in raw for token in FORBIDDEN_ARG_TOKENS):
        raise ValidationContractError(
            f"Forbidden shell metacharacter in validation argument: {raw!r}", code="VALIDATION_ARG_REJECTED"
        )
    if raw.strip() in FORBIDDEN_ARG_FLAGS:
        raise ValidationContractError(
            f"Inline/shell execution flag '{raw}' is prohibited.", code="VALIDATION_ARG_REJECTED"
        )
    if raw.startswith("-"):
        if raw not in tool.schema.allowed_flags:
            raise ValidationContractError(
                f"Validation flag '{raw}' is not in the trusted argument schema for '{tool.tool_id}'.",
                code="VALIDATION_ARG_NOT_ALLOWED",
            )
        return raw, None
    if not tool.schema.allow_workspace_paths or tool.schema.max_positionals <= 0:
        raise ValidationContractError(
            "Validation tool does not accept positional path arguments.", code="VALIDATION_ARG_REJECTED"
        )
    if workspace_root is None:
        raise ValidationContractError("Validation workspace is required for path arguments.", code="VALIDATION_WORKSPACE_INVALID")
    _root, rel_text = resolve_workspace_path(workspace_root, raw)
    return rel_text, Path(rel_text)


def sanitize_environment(workspace_root: str | Path, *, host_env: dict[str, str] | None = None) -> dict[str, str]:
    """Build a minimal deterministic environment with no secrets or proxies."""
    source = os.environ if host_env is None else host_env
    env: dict[str, str] = {}
    for key, value in source.items():
        upper = key.upper()
        if upper not in APPROVED_ENV_KEYS:
            continue
        if any(fragment in upper for fragment in _FORBIDDEN_ENV_FRAGMENTS):
            continue
        env[key] = value
    root = Path(os.path.realpath(workspace_root))
    tmp = root / ".mercurivops-validation-tmp"
    tmp.mkdir(exist_ok=True)
    _contains_link_escape(root, tmp)  # tmp is newly created; reject if replaced by a link
    env["TEMP"] = str(tmp)
    env["TMP"] = str(tmp)
    env["TMPDIR"] = str(tmp)
    env["PYTHONNOUSERSITE"] = "1"
    # A fix can keep a file's size and land in the same second as the failing run. Python would then
    # reuse the compiled copy of the old code and report a correct fix as still failing.
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # Explicitly ensure proxy/credential variables never survive.
    for key in list(env):
        upper = key.upper()
        if any(fragment in upper for fragment in ("PROXY", "KEY", "TOKEN", "SECRET", "PASSWORD")):
            env.pop(key, None)
    return env


def interpreter_library_path(executable: str) -> dict[str, str]:
    """Where a shared-library build of this server's own Python finds ``libpython``; empty on Windows.

    Taken from the installation itself, never from the host environment. Without it such a build fails,
    or silently loads another installation's library, once the environment is scrubbed.
    """
    if os.path.realpath(executable) != os.path.realpath(sys.executable):
        return {}
    library = Path(sys.base_prefix) / "lib"
    return {"LD_LIBRARY_PATH": str(library)} if any(library.glob("libpython*.so*")) else {}


def _redact_output(value: str) -> str:
    if "PRIVATE KEY-----" in value:
        return "[redacted]"
    lines = []
    for line in value.splitlines():
        if not safe_text(line) or SECRET_LINE.search(line):
            lines.append("[redacted]")
        else:
            lines.append(line)
    return "\n".join(lines)


def _bounded_output(stdout: str, stderr: str, limit: int) -> dict[str, Any]:
    out = _redact_output(stdout).encode("utf-8")
    err = _redact_output(stderr).encode("utf-8")
    out_kept = out[: limit - min(len(err), limit // 2)]
    err_kept = err[: limit - len(out_kept)]
    return {
        "stdout": out_kept.decode("utf-8", errors="ignore"),
        "stderr": err_kept.decode("utf-8", errors="ignore"),
        "truncated": len(out_kept) + len(err_kept) < len(out) + len(err),
    }


def _resolve_trusted_executable(executable_id: str, configured_path: str | None) -> tuple[str, str]:
    # A configured path may not be a link. Our own interpreter is not user input, and on Linux it usually is one
    # (python -> python3.12), so follow it to the real file that will be checked and run.
    candidate = Path(configured_path or os.path.realpath(sys.executable))
    if not candidate.is_absolute():
        raise ValidationContractError(
            f"Trusted executable '{executable_id}' must be configured as an absolute path.",
            code="VALIDATION_TOOL_CONFIG_INVALID",
        )
    if _is_link_or_reparse(candidate):
        raise ValidationContractError(
            f"Trusted executable '{executable_id}' cannot be a symlink or reparse point.",
            code="VALIDATION_TOOL_CONFIG_INVALID",
        )
    resolved = Path(os.path.realpath(candidate))
    if not resolved.is_file():
        raise ValidationContractError(
            f"Trusted executable '{executable_id}' does not exist.", code="VALIDATION_TOOL_CONFIG_INVALID"
        )
    return executable_id, str(resolved)


def build_default_validation_contract(
    *, trusted_executable_paths: dict[str, str] | None = None, executable_path: str | None = None
) -> ValidationContract:
    """Build the server-side trusted validation contract (never client-supplied)."""
    configured = dict(trusted_executable_paths or {})
    if executable_path:
        configured.setdefault("python", executable_path)
    exec_id, exec_path = _resolve_trusted_executable("python", configured.get("python"))
    tools = {
        "python-pytest": TrustedTool(
            tool_id="python-pytest",
            executable_id=exec_id,
            executable_path=exec_path,
            base_args=("-m", "pytest", "-q"),
            schema=ToolArgumentSchema(
                allowed_flags=("--tb=short", "-x", "--disable-warnings"),
                allow_workspace_paths=True,
                max_positionals=8,
                max_args=MAX_ARGS,
            ),
            timeout_seconds=60,
            max_output_bytes=32_768,
        ),
    }
    contract_body = {
        "schema_version": VALIDATION_CONTRACT_SCHEMA,
        "default_tool_id": "python-pytest",
        "tools": [
            {
                "tool_id": tool.tool_id,
                "executable_id": tool.executable_id,
                "executable_basename": Path(tool.executable_path).name,
                "executable_sha256": _sha256_file(tool.executable_path),
                "base_args": list(tool.base_args),
                "allowed_flags": list(tool.schema.allowed_flags),
                "allow_workspace_paths": tool.schema.allow_workspace_paths,
                "max_positionals": tool.schema.max_positionals,
                "timeout_seconds": tool.timeout_seconds,
                "max_output_bytes": tool.max_output_bytes,
                "require_network_isolation": tool.require_network_isolation,
            }
            for tool in tools.values()
        ],
    }
    revision = "vc_" + _sha256_text(_canonical_json(contract_body))[:24]
    return ValidationContract(
        contract_revision=revision, tools=tools, default_tool_id="python-pytest"
    )


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class ValidationRunner:
    """Validate invocations against the contract and execute via an isolation backend."""

    def __init__(
        self,
        contract: ValidationContract,
        *,
        isolation_backend: ValidationIsolationBackend | None = None,
    ) -> None:
        self.contract = contract
        self.isolation_backend = isolation_backend or FailClosedIsolationBackend()

    @staticmethod
    def _tool_identity(tool: TrustedTool | None) -> dict[str, Any]:
        if tool is None:
            return {}
        try:
            digest = _sha256_file(tool.executable_path)
        except OSError:
            digest = "unavailable"
        return {
            "executable_id": tool.executable_id,
            "executable_basename": Path(tool.executable_path).name,
            "executable_sha256": digest,
        }

    def _blocked(self, *, tool_id: str | None, tool: TrustedTool | None, message: str, code: str, isolation: dict[str, Any], args: list[str] | None = None) -> ValidationResult:
        result = ValidationResult(
            status="blocked",
            executed=False,
            code=code,
            message=_redact_output(message)[:1000],
            tool_id=tool_id,
            tool_identity=self._tool_identity(tool),
            arguments=list(args or []),
            cwd_scope=".",
            contract_revision=self.contract.contract_revision,
            isolation=isolation,
        )
        result.result_digest = compute_validation_result_digest(result)
        return result

    def run(
        self,
        invocation: ValidationInvocation,
        *,
        workspace_root: str | Path,
        raise_on_blocked: bool = False,
    ) -> ValidationResult:
        isolation_probe = dict(self.isolation_backend.probe())
        isolation_info = {
            "backend_id": isolation_probe.get("backend_id", type(self.isolation_backend).__name__),
            "available": bool(isolation_probe.get("available")),
            "enforced_controls": list(isolation_probe.get("enforced_controls") or []),
            "reason": isolation_probe.get("reason"),
        }
        try:
            tool = self.contract.tool(invocation.tool_id)
            if len(invocation.args) > tool.schema.max_args:
                raise ValidationContractError("Too many validation arguments.", code="VALIDATION_ARG_REJECTED")
            root = Path(os.path.realpath(workspace_root))
            if not root.is_dir():
                raise ValidationContractError("Validation workspace does not exist.", code="VALIDATION_WORKSPACE_INVALID")
            normalized_args: list[str] = []
            positional = 0
            for raw in invocation.args:
                text, path_arg = _validate_argument(raw, tool, root)
                if path_arg is not None:
                    positional += 1
                    if positional > tool.schema.max_positionals:
                        raise ValidationContractError(
                            "Too many positional path arguments for validation tool.",
                            code="VALIDATION_ARG_REJECTED",
                        )
                normalized_args.append(text)
            exe_path = Path(tool.executable_path)
            if _is_link_or_reparse(exe_path) or not Path(os.path.realpath(exe_path)).is_file():
                raise ValidationContractError(
                    "Trusted executable failed integrity verification.", code="VALIDATION_TOOL_CONFIG_INVALID"
                )
            if tool.require_network_isolation and (
                not isolation_info["available"]
                or "network_denied" not in isolation_info["enforced_controls"]
                or "workspace_fs_contained" not in isolation_info["enforced_controls"]
            ):
                raise ValidationIsolationUnavailable(
                    str(isolation_probe.get("reason") or "Isolation backend does not enforce required controls.")
                )
            env = {**sanitize_environment(root), **interpreter_library_path(str(exe_path))}
            try:
                raw_result = self.isolation_backend.run(
                    executable=str(Path(os.path.realpath(exe_path))),
                    args=[*tool.base_args, *normalized_args],
                    cwd=str(root),
                    env=env,
                    timeout_seconds=min(max(1, int(tool.timeout_seconds)), MAX_TIMEOUT_SECONDS),
                    max_output_bytes=min(max(512, int(tool.max_output_bytes)), MAX_OUTPUT_BYTES),
                )
            finally:
                tmp = root / ".mercurivops-validation-tmp"
                try:
                    if tmp.is_dir() and not _is_link_or_reparse(tmp):
                        for child in tmp.iterdir():
                            if child.is_file():
                                child.unlink()
                        tmp.rmdir()
                except OSError:
                    pass
            timed_out = bool(raw_result.get("timed_out"))
            exit_code = raw_result.get("exit_code")
            bounded = _bounded_output(
                str(raw_result.get("stdout") or ""),
                str(raw_result.get("stderr") or ""),
                int(tool.max_output_bytes),
            )
            if timed_out:
                status, code = "timed_out", "VALIDATION_TIMEOUT"
            elif bool(raw_result.get("truncated")) or bounded["truncated"]:
                status, code = "failed", "VALIDATION_OUTPUT_LIMIT_EXCEEDED"
            elif exit_code == 0:
                status, code = "passed", None
            else:
                status, code = "failed", "VALIDATION_COMMAND_FAILED"
                # Already redacted and bounded. Without it "exit_code=1" cannot be diagnosed.
                logging.getLogger(__name__).warning(
                    "validation.command_failed exit_code=%s output=%s",
                    exit_code, (bounded["stderr"] + bounded["stdout"])[-1500:])
            result = ValidationResult(
                status=status,
                executed=True,
                code=code,
                tool_id=tool.tool_id,
                tool_identity={
                    "executable_id": tool.executable_id,
                    "executable_basename": Path(tool.executable_path).name,
                    "executable_sha256": _sha256_file(tool.executable_path),
                },
                arguments=[*tool.base_args, *normalized_args],
                cwd_scope=".",
                contract_revision=self.contract.contract_revision,
                exit_code=int(exit_code) if isinstance(exit_code, int) else None,
                stdout=bounded["stdout"],
                stderr=bounded["stderr"],
                truncated=bool(raw_result.get("truncated")) or bounded["truncated"],
                timed_out=timed_out,
                duration_ms=raw_result.get("duration_ms"),
                isolation=isolation_info,
            )
            result.result_digest = compute_validation_result_digest(result)
            return result
        except ValidationContractError as exc:
            result = self._blocked(
                tool_id=invocation.tool_id,
                tool=self.contract.tools.get(invocation.tool_id),
                message=exc.message,
                code=exc.code,
                isolation=isolation_info,
                args=list(invocation.args),
            )
        except ValidationIsolationUnavailable as exc:
            result = self._blocked(
                tool_id=invocation.tool_id,
                tool=self.contract.tools.get(invocation.tool_id),
                message=str(exc),
                code=ValidationIsolationUnavailable.code,
                isolation=isolation_info,
                args=list(invocation.args),
            )
        except Exception as exc:
            result = self._blocked(
                tool_id=invocation.tool_id,
                tool=self.contract.tools.get(invocation.tool_id),
                message=f"Validation execution failed closed: {type(exc).__name__}: {exc}",
                code="VALIDATION_EXECUTION_FAILED",
                isolation=isolation_info,
                args=list(invocation.args),
            )
        if raise_on_blocked and result.status == "blocked":
            raise ValidationIsolationUnavailable(result.message or result.code or "Validation blocked.")
        return result


def compute_validation_result_digest(result: ValidationResult) -> str:
    payload = result.model_dump(exclude={"result_digest"})
    return "vres_" + _sha256_text(_canonical_json(payload))


def default_validation_invocation(contract: ValidationContract) -> ValidationInvocation:
    return ValidationInvocation(tool_id=contract.default_tool_id, args=[])
