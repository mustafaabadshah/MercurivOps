"""M40-A validation capability boundary tests (offline, no live providers)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from support_m40a_validation import TestOnlySimulatedIsolationBackend

from foundation.v3 import validation_contract
from foundation.v3.validation_contract import (
    MAX_ARGS,
    FailClosedIsolationBackend,
    ValidationContractError,
    ValidationInvocation,
    ValidationRunner,
    build_default_validation_contract,
    compute_validation_result_digest,
    resolve_workspace_path,
    sanitize_environment,
)


class _FakeBackend:
    def __init__(self, *, available: bool = True, controls=None, run_result=None, run_error=None):
        self.available = available
        self.controls = controls if controls is not None else ["network_denied", "workspace_fs_contained"]
        self.run_result = run_result or {}
        self.run_error = run_error
        self.calls: list[dict] = []

    def probe(self):
        return {
            "available": self.available,
            "backend_id": "fake-test-backend",
            "enforced_controls": list(self.controls),
            "reason": "test fake",
        }

    def run(self, **kwargs):
        self.calls.append(kwargs)
        if self.run_error is not None:
            raise self.run_error
        return dict(self.run_result)


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "calculator.py").write_text("def multiply(a, b):\n    return a + b\n", encoding="utf-8")
    (root / "test_calculator.py").write_text("from calculator import multiply\n\ndef test_m():\n    assert multiply(3, 4) == 12\n", encoding="utf-8")
    return root


def test_default_contract_is_trusted_absolute_and_deterministic():
    contract_a = build_default_validation_contract()
    contract_b = build_default_validation_contract()
    assert contract_a.contract_revision == contract_b.contract_revision
    assert contract_a.contract_revision.startswith("vc_")
    tool = contract_a.tool("python-pytest")
    assert Path(tool.executable_path).is_absolute()
    assert tool.executable_path == os.path.realpath(tool.executable_path)
    assert list(tool.base_args) == ["-m", "pytest", "-q"]
    summary = contract_a.public_summary()
    assert summary["network_isolation_required"] is True
    assert summary["shell_allowed"] is False
    assert summary["tools"] == ["python-pytest"]


def test_default_contract_rejects_relative_or_missing_executable(tmp_path: Path):
    with pytest.raises(ValidationContractError) as rel:
        build_default_validation_contract(executable_path="python.exe")
    assert rel.value.code == "VALIDATION_TOOL_CONFIG_INVALID"
    with pytest.raises(ValidationContractError):
        build_default_validation_contract(executable_path=str(tmp_path / "missing-python.exe"))


def test_fail_closed_backend_blocks_without_execution(workspace: Path):
    contract = build_default_validation_contract()
    runner = ValidationRunner(contract, isolation_backend=FailClosedIsolationBackend())
    result = runner.run(
        ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace
    )
    assert result.status == "blocked"
    assert result.executed is False
    assert result.code == "VALIDATION_ISOLATION_UNAVAILABLE"
    assert result.stdout == "" and result.stderr == ""
    assert result.exit_code is None
    assert result.isolation["available"] is False
    # Tmp directory must not be left behind by a blocked run.
    assert not (workspace / ".mercurivops-validation-tmp").exists()


def test_backend_missing_required_control_fails_closed(workspace: Path):
    backend = _FakeBackend(controls=["network_denied"])
    runner = ValidationRunner(build_default_validation_contract(), isolation_backend=backend)
    result = runner.run(ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace)
    assert result.status == "blocked"
    assert result.code == "VALIDATION_ISOLATION_UNAVAILABLE"
    assert backend.calls == []
    backend_fs = _FakeBackend(controls=["workspace_fs_contained"])
    result2 = ValidationRunner(
        build_default_validation_contract(), isolation_backend=backend_fs
    ).run(ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace)
    assert result2.status == "blocked"
    assert backend_fs.calls == []


def test_backend_exception_is_blocked_and_not_reported_executed(workspace: Path):
    backend = _FakeBackend(run_error=RuntimeError("sandbox crashed"))
    result = ValidationRunner(
        build_default_validation_contract(), isolation_backend=backend
    ).run(ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace)
    assert result.status == "blocked"
    assert result.executed is False
    assert result.code == "VALIDATION_EXECUTION_FAILED"


@pytest.mark.parametrize(
    "args,expected_code",
    [
        (["-c", "print(1)"], "VALIDATION_ARG_REJECTED"),
        (["-e", "import os"], "VALIDATION_ARG_REJECTED"),
        (["--exec", "x"], "VALIDATION_ARG_REJECTED"),
        (["-m", "pytest"], "VALIDATION_ARG_REJECTED"),
        (["--unknown-flag"], "VALIDATION_ARG_NOT_ALLOWED"),
        (["test_a.py;rm"], "VALIDATION_ARG_REJECTED"),
        (["test_a.py", "&&", "x"], "VALIDATION_ARG_REJECTED"),
        (["$(whoami)"], "VALIDATION_ARG_REJECTED"),
        (["`id`"], "VALIDATION_ARG_REJECTED"),
        (["../outside.py"], "VALIDATION_PATH_REJECTED"),
        (["C:/Windows/win.ini"], "VALIDATION_PATH_REJECTED"),
        (["a\\b.py"], "VALIDATION_PATH_REJECTED"),
        ([".git/config"], "VALIDATION_PATH_REJECTED"),
        (["-x", "test_calculator.py"], "VALIDATION_ARG_REJECTED"),
    ],
)
def test_argument_contract_rejects_shell_metacharacters_and_escapes(
    workspace: Path, args, expected_code
):
    backend = _FakeBackend(run_result={"exit_code": 0, "stdout": "", "stderr": ""})
    result = ValidationRunner(
        build_default_validation_contract(), isolation_backend=backend
    ).run(
        ValidationInvocation(tool_id="python-pytest", args=args), workspace_root=workspace
    )
    if expected_code == "VALIDATION_ARG_REJECTED" and args and args[0] == "-x":
        # -x is an approved flag; the follow-up path argument is valid.
        assert result.executed is True
        return
    assert result.status == "blocked"
    assert result.code == expected_code
    assert backend.calls == []


def test_unknown_tool_and_too_many_args_blocked(workspace: Path):
    backend = _FakeBackend()
    runner = ValidationRunner(build_default_validation_contract(), isolation_backend=backend)
    unknown = runner.run(ValidationInvocation(tool_id="bash"), workspace_root=workspace)
    assert unknown.status == "blocked"
    assert unknown.code == "VALIDATION_TOOL_NOT_ALLOWED"
    with pytest.raises(ValidationError):
        ValidationInvocation(tool_id="python-pytest", args=["x"] * (MAX_ARGS + 1))
    too_many_paths = runner.run(
        ValidationInvocation(tool_id="python-pytest", args=["a.py"] * 9), workspace_root=workspace
    )
    assert too_many_paths.status == "blocked"
    assert too_many_paths.code == "VALIDATION_ARG_REJECTED"
    assert backend.calls == []


def test_workspace_path_rejects_symlink_escape_when_supported(workspace: Path, tmp_path: Path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    link = workspace / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted in this environment")
    with pytest.raises(ValidationContractError) as exc:
        resolve_workspace_path(workspace, "link.txt")
    assert exc.value.code in {"VALIDATION_PATH_ESCAPE", "VALIDATION_PATH_REJECTED"}


def test_sanitize_environment_is_minimal_and_scrubbed(workspace: Path):
    host_env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
        "WINDIR": os.environ.get("WINDIR", "C:\\Windows"),
        "LANG": "en_US.UTF-8",
        "PATH": "C:\\evil\\bin",
        "PYTHONPATH": "C:\\evil\\pypath",
        "OPENAI_API_KEY": "sk-secret-value",
        "MERCURIVOPS_SECRET": "secret",
        "HTTPS_PROXY": "http://proxy:8080",
        "HTTP_PROXY": "http://proxy:8080",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "SOME_TOKEN": "tok",
        "MERCURIVOPS_ENCRYPTION_KEY": "enc-key",
    }
    env = sanitize_environment(workspace, host_env=host_env)
    assert "PATH" not in env
    assert "PYTHONPATH" not in env
    assert "HTTPS_PROXY" not in env and "HTTP_PROXY" not in env
    assert "OPENAI_API_KEY" not in env
    assert "MERCURIVOPS_SECRET" not in env and "SOME_TOKEN" not in env
    assert "MERCURIVOPS_ENCRYPTION_KEY" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert env["LANG"] == "en_US.UTF-8"
    assert env["PYTHONNOUSERSITE"] == "1"
    assert env["PYTHONUTF8"] == "1"
    for key in ("TEMP", "TMP", "TMPDIR"):
        tmp = Path(env[key])
        assert tmp.parent == Path(os.path.realpath(workspace))
        assert tmp.name == ".mercurivops-validation-tmp"


def test_output_redaction_bounds_timeout_and_digest(workspace: Path):
    contract = build_default_validation_contract()
    secret_output = (
        "line one\n"
        "API_KEY=supersecret123\n"
        "Authorization: Bearer abcdef123456\n"
        "ghp_abcdefgh12345678\n"
        "ca_abcd1234\n"
        "token: topsecret\n"
    )
    backend = _FakeBackend(run_result={"exit_code": 1, "stdout": secret_output, "stderr": "err\n"})
    result = ValidationRunner(contract, isolation_backend=backend).run(
        ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace
    )
    assert result.status == "failed"
    assert result.code == "VALIDATION_COMMAND_FAILED"
    assert result.exit_code == 1
    dumped = result.model_dump(mode="json")
    text = json.dumps(dumped)
    for secret in (
        "supersecret123",
        "abcdef123456",
        "ghp_abcdefgh12345678",
        "ca_abcd1234",
        "topsecret",
    ):
        assert secret not in text
    assert "[redacted]" in result.stdout
    assert result.result_digest.startswith("vres_")
    assert result.result_digest == compute_validation_result_digest(result)
    assert result.tool_identity["executable_id"] == "python"
    assert result.contract_revision == contract.contract_revision
    assert result.cwd_scope == "."
    assert result.arguments == ["-m", "pytest", "-q"]

    timeout_backend = _FakeBackend(run_result={"exit_code": None, "stdout": "x", "timed_out": True})
    timed = ValidationRunner(contract, isolation_backend=timeout_backend).run(
        ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace
    )
    assert timed.status == "timed_out"
    assert timed.code == "VALIDATION_TIMEOUT"
    assert timed.timed_out is True

    trunc_backend = _FakeBackend(
        run_result={"exit_code": 0, "stdout": "y" * 100_000, "stderr": "", "truncated": True}
    )
    truncated = ValidationRunner(contract, isolation_backend=trunc_backend).run(
        ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace
    )
    assert truncated.status == "failed"
    assert truncated.code == "VALIDATION_OUTPUT_LIMIT_EXCEEDED"
    assert truncated.truncated is True

    pass_backend = _FakeBackend(run_result={"exit_code": 0, "stdout": "1 passed\n", "stderr": ""})
    passed = ValidationRunner(contract, isolation_backend=pass_backend).run(
        ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace
    )
    assert passed.status == "passed"
    assert passed.code is None
    assert passed.executed is True
    assert passed.result_digest != result.result_digest


def test_approved_flag_and_workspace_path_are_allowed(workspace: Path):
    backend = _FakeBackend(run_result={"exit_code": 0, "stdout": "", "stderr": ""})
    result = ValidationRunner(
        build_default_validation_contract(), isolation_backend=backend
    ).run(
        ValidationInvocation(tool_id="python-pytest", args=["-x", "test_calculator.py"]),
        workspace_root=workspace,
    )
    assert result.status == "passed"
    assert backend.calls[0]["args"] == ["-m", "pytest", "-q", "-x", "test_calculator.py"]
    assert backend.calls[0]["env"].get("OPENAI_API_KEY") is None


def test_test_only_simulated_backend_executes_real_local_pytest(workspace: Path):
    """Explicitly test-only mechanics check; NOT OS isolation evidence."""
    contract = build_default_validation_contract()
    backend = TestOnlySimulatedIsolationBackend()
    assert backend.probe()["test_only"] is True
    assert backend.probe()["os_enforced"] is False
    runner = ValidationRunner(contract, isolation_backend=backend)
    result = runner.run(ValidationInvocation(tool_id="python-pytest"), workspace_root=workspace)
    assert result.executed is True
    assert result.exit_code == 1
    assert result.status == "failed"
    assert result.isolation["backend_id"] == backend.backend_id
    assert not (workspace / ".mercurivops-validation-tmp").exists()


def test_default_interpreter_behind_a_link_is_accepted_but_a_configured_link_is_not(monkeypatch):
    """Linux installs start Python through a link; the default must still work there."""
    real = os.path.realpath(sys.executable)
    monkeypatch.setattr(sys, "executable", "python-link")
    monkeypatch.setattr(os.path, "realpath", lambda path: real)
    assert build_default_validation_contract().tool("python-pytest").executable_path == real

    monkeypatch.setattr(validation_contract, "_is_link_or_reparse", lambda path: True)
    with pytest.raises(ValidationContractError):
        build_default_validation_contract(executable_path=real)
