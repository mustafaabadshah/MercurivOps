"""P7 / M40 First Real Engineering Workflow tests (offline, zero live calls)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from foundation.trusted_principal import controlled_verified_human_principal
from foundation.v3.engineering_workflow import (
    DEFAULT_APPROVAL_OPERATIONS,
    READ_ONLY_PROVIDER_OPERATIONS,
    EngineeringWorkflowError,
    GatewayEngineeringModel,
    ModelInvestigationProposal,
    ModelProposalError,
    ProposedEdit,
    WorkflowAuditEvent,
    execute_approved_github_change,
    issue_workflow_approval,
    run_first_engineering_workflow,
    verify_workflow_audit_chain,
)
from foundation.v3.github_engineering import (
    GitHubExecutionEngine,
    StatefulGitHubHarness,
)
from foundation.v3.verification import _dir_hashes

BUGGY_CALCULATOR = "def multiply(a, b):\n    return a + b\n"
FIXED_CALCULATOR = "def multiply(a, b):\n    return a * b\n"
TEST_CALCULATOR = (
    "from calculator import multiply\n"
    "\n"
    "\n"
    "def test_multiply():\n"
    "    assert multiply(3, 4) == 12\n"
)
RAW_LOG_SECRET = "ghp_supersecrettest1234567890"


@pytest.fixture(autouse=True)
def _venv_scripts_on_path(monkeypatch):
    """Make the active interpreter's `python`/`pytest` first on PATH for governed commands."""
    scripts = str(Path(sys.executable).parent)
    monkeypatch.setenv("PATH", scripts + os.pathsep + os.environ.get("PATH", ""))


def _write_lf(path: Path, text: str) -> None:
    path.write_bytes(text.encode("utf-8"))


def _make_git_repo(
    tmp_path: Path,
    *,
    calculator: str = BUGGY_CALCULATOR,
) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _write_lf(repo / "calculator.py", calculator)
    _write_lf(repo / "test_calculator.py", TEST_CALCULATOR)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "ci@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "CI"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "add", "calculator.py", "test_calculator.py"],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "initial fixture"],
        check=True,
        capture_output=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return repo, head


def _make_harness(
    head: str,
    *,
    calculator: str = BUGGY_CALCULATOR,
    failing_run: bool = True,
) -> StatefulGitHubHarness:
    harness = StatefulGitHubHarness(
        base_commit=head,
        initial_files={"calculator.py": calculator, "test_calculator.py": TEST_CALCULATOR},
    )
    if failing_run:
        harness.runs[7001] = {
            "id": 7001,
            "workflow_id": "101",
            "name": "CI",
            "status": "completed",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": head,
            "event": "push",
            "attempt": 1,
            "html_url": f"https://github.com/{harness.full_name}/actions/runs/7001",
        }
        harness.jobs[7001] = [
            {
                "id": 70011,
                "name": "test",
                "status": "completed",
                "conclusion": "failure",
                "failed_step": "Run pytest",
            }
        ]
        harness.logs[7001] = (
            "Run pytest -q\n"
            "FAILED test_calculator.py::test_multiply - AssertionError: assert 7 == 12\n"
            "1 failed in 0.12s\n"
            f"debug token={RAW_LOG_SECRET}\n"
        )
    return harness


def _proposal() -> ModelInvestigationProposal:
    return ModelInvestigationProposal(
        root_cause="multiply() adds operands instead of multiplying them",
        explanation="The failing assertion expects 12 for 3*4 but the implementation returns 3+4=7.",
        edits=[ProposedEdit(path="calculator.py", action="modify", content=FIXED_CALCULATOR)],
        confidence=0.99,
    )


class FakeEngineeringProposer:
    def __init__(self, proposal=None, *, error: Exception | None = None) -> None:
        self.proposal = proposal if proposal is not None else _proposal()
        self.error = error
        self.calls: list[dict] = []

    def describe(self) -> dict:
        return {"provider": "scripted-test", "model": "fake-engineering-proposer", "live_calls": False}

    def propose(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.proposal


def _workflow_kwargs(
    repo: Path,
    harness: StatefulGitHubHarness,
    proposer,
    **overrides,
) -> dict:
    params = {
        "workspace_id": "ws_p7",
        "project_id": "proj_p7",
        "engine": GitHubExecutionEngine(harness),
        "installation_id": harness.installation_id,
        "repository_id": harness.repository_id,
        "source_root": repo,
        "proposer": proposer,
        "objective": "Investigate the failing CI test and prepare a minimal fix",
        "evidence_paths": ["calculator.py", "test_calculator.py"],
        "target_branch": "mercurivops/fix-multiply",
        "validation_executable": "python",
        "validation_args": ["-m", "pytest", "-q"],
        "workspace_base_dir": repo.parent / "exec_ws",
    }
    params.update(overrides)
    return params


def test_p7_first_engineering_workflow_end_to_end(tmp_path):
    repo, head = _make_git_repo(tmp_path)
    source_hashes_before = _dir_hashes(repo)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    kwargs = _workflow_kwargs(repo, harness, proposer)
    engine = kwargs["engine"]

    result = run_first_engineering_workflow(**kwargs)

    assert result.status == "AWAITING_APPROVAL"
    assert result.approval_required is True
    assert result.approval_operations == list(DEFAULT_APPROVAL_OPERATIONS)

    # CI evidence was read and logs were redacted.
    assert result.failing_run["id"] == 7001
    assert result.triage.failure_category == "test_failure"
    assert result.log_redacted_count >= 1
    assert RAW_LOG_SECRET not in result.log_excerpt
    assert "[REDACTED]" in result.log_excerpt
    assert "test_multiply" in result.log_excerpt
    assert {item["path"] for item in result.evidence_files} == {"calculator.py", "test_calculator.py"}

    # Model received redacted logs + pinned evidence.
    assert len(proposer.calls) == 1
    model_call = proposer.calls[0]
    assert RAW_LOG_SECRET not in model_call["log_excerpt"]
    assert {item["path"] for item in model_call["evidence_files"]} == {"calculator.py", "test_calculator.py"}
    assert result.root_cause.startswith("multiply() adds operands")

    # Isolated workspace reproduced failure, applied patch, passed validation, and preserved source.
    assert result.workspace_mode == "git_worktree"
    assert int(result.baseline_command["exit_code"]) != 0
    assert result.baseline_command["timed_out"] is False
    assert int(result.validation_command["exit_code"]) == 0
    assert result.validation_command["timed_out"] is False
    assert [change["path"] for change in result.patch["changed_files"]] == ["calculator.py"]
    assert "-    return a + b" in result.patch["unified_diff"]
    assert "+    return a * b" in result.patch["unified_diff"]
    assert result.verification["verified"] is True
    assert result.verification["verdict"] == "PASS"
    assert result.verification["original_preserved"] is True
    assert result.verification["reasons"] == []
    assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR
    assert _dir_hashes(repo) == source_hashes_before
    assert not (repo.parent / "exec_ws" / result.exec_workspace_id).exists()

    # Proposal is digest-bound and no GitHub mutation was executed.
    gh = result.github_proposal
    assert gh.target_branch == "mercurivops/fix-multiply"
    assert gh.base_commit == head
    assert gh.base_branch == "main"
    assert [f.path for f in gh.files] == ["calculator.py"]
    assert gh.files[0].action == "modify"
    assert gh.files[0].expected_base_sha256 == hashlib.sha256(BUGGY_CALCULATOR.encode()).hexdigest()
    assert gh.files[0].proposed_sha256 == hashlib.sha256(FIXED_CALCULATOR.encode()).hexdigest()
    assert set(gh.required_permissions) == {"contents:write", "pull_requests:write"}
    assert gh.proposal_digest

    request_ops = {entry["op"] for entry in harness.requests}
    assert request_ops <= READ_ONLY_PROVIDER_OPERATIONS
    assert set(harness.branches) == {"main"}
    assert harness.pulls == {}
    assert len(engine.receipts) == 0

    # Local audit chain is complete and tamper-evident.
    assert verify_workflow_audit_chain(result.audit_events) is True
    stages = [event.stage for event in result.audit_events]
    for required_stage in (
        "workflow_started",
        "repository_inspected",
        "ci_evidence_collected",
        "workspace_created",
        "evidence_collected",
        "baseline_reproduced",
        "model_proposal_received",
        "patch_validated",
        "patch_applied",
        "validation_completed",
        "verification_completed",
        "workspace_cleaned",
        "proposal_prepared",
        "awaiting_human_approval",
    ):
        assert required_stage in stages
    assert stages[-1] == "awaiting_human_approval"
    assert RAW_LOG_SECRET not in json.dumps([event.model_dump() for event in result.audit_events])
    tampered = result.audit_events[:]
    tampered[0] = tampered[0].model_copy(update={"detail": {"tampered": True}})
    assert verify_workflow_audit_chain(tampered) is False


def test_p7_approval_gate_and_execution_verification(tmp_path):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    proposer = FakeEngineeringProposer()
    kwargs = _workflow_kwargs(repo, harness, proposer)
    engine = kwargs["engine"]
    result = run_first_engineering_workflow(**kwargs)
    proposal = result.github_proposal

    with pytest.raises(PermissionError, match="approval"):
        execute_approved_github_change(engine=engine, proposal=proposal, approval=None)

    with pytest.raises(PermissionError, match="self-approve"):
        issue_workflow_approval(proposal, actor_id="agent:planner", actor_role="owner")
    with pytest.raises(PermissionError, match="owner/admin"):
        issue_workflow_approval(proposal, actor_id="member_1", actor_role="member")

    # Partial approval is rejected before any external mutation.
    verified_owner = controlled_verified_human_principal(
        user_id="owner_1",
        workspace_id=proposal.workspace_id,
        project_id=proposal.project_id,
        role="owner",
    )
    partial = issue_workflow_approval(
        proposal,
        actor_id="owner_1",
        actor_role="owner",
        approved_operations=["github.branch.create"],
    )
    with pytest.raises(PermissionError, match="server-verified human principal"):
        execute_approved_github_change(engine=engine, proposal=proposal, approval=partial)
    with pytest.raises(PermissionError, match="must authorize all required"):
        execute_approved_github_change(
            engine=engine,
            proposal=proposal,
            approval=partial,
            verified_principal=verified_owner,
        )
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness.requests
    )
    assert set(harness.branches) == {"main"}
    assert harness.pulls == {}

    approval = issue_workflow_approval(proposal, actor_id="owner_1", actor_role="owner")

    with pytest.raises(PermissionError, match="expired"):
        execute_approved_github_change(
            engine=engine,
            proposal=proposal,
            approval=approval,
            verified_principal=verified_owner,
            now=approval.expires_at + 5,
        )
    with pytest.raises(PermissionError, match="revoked"):
        execute_approved_github_change(
            engine=engine,
            proposal=proposal,
            approval=approval,
            verified_principal=verified_owner,
            repo_revoked=True,
        )
    with pytest.raises(PermissionError, match="emergency halt"):
        execute_approved_github_change(
            engine=engine,
            proposal=proposal,
            approval=approval,
            verified_principal=verified_owner,
            kill_switch_state="emergency_halt",
        )
    tampered_proposal = proposal.model_copy(update={"proposal_digest": "0" * 64})
    with pytest.raises(PermissionError, match=r"digest|scope|mismatch"):
        execute_approved_github_change(
            engine=engine,
            proposal=tampered_proposal,
            approval=approval,
            verified_principal=verified_owner,
        )
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness.requests
    )
    assert set(harness.branches) == {"main"}
    assert harness.pulls == {}

    out = execute_approved_github_change(
        engine=engine,
        proposal=proposal,
        approval=approval,
        verified_principal=verified_owner,
        operation_prefix="p7-op-1",
        commit_message="Fix multiply implementation",
        title="Fix multiply CI failure",
        body="Verified locally by MercurivOps engineering workflow.",
        draft=True,
    )
    assert out["status"] == "SUCCEEDED"
    assert out["verified"] is True
    assert out["branch"]["verified"] is True
    assert out["commit"]["verified"] is True
    assert out["pull"]["verified"] is True
    assert out["pull"]["changed_files"] == ["calculator.py"]
    assert harness.pulls[out["pull"]["pr_number"]]["draft"] is True
    assert len(harness.pulls) == 1
    assert set(harness.branches) == {"main", "mercurivops/fix-multiply"}

    events = [WorkflowAuditEvent.model_validate(item) for item in out["audit_events"]]
    assert verify_workflow_audit_chain(events) is True
    assert [event.stage for event in events] == [
        "github_mutation_authorized",
        "github_branch_created",
        "github_commit_created",
        "github_pull_created",
    ]

    # Idempotent replay creates no duplicate pull request or commit.
    replay = execute_approved_github_change(
        engine=engine,
        proposal=proposal,
        approval=approval,
        verified_principal=verified_owner,
        operation_prefix="p7-op-1",
        commit_message="Fix multiply implementation",
        title="Fix multiply CI failure",
        body="Verified locally by MercurivOps engineering workflow.",
        draft=True,
    )
    assert replay["status"] == "SUCCEEDED"
    assert replay["verified"] is True
    assert len(harness.pulls) == 1
    assert len([entry for entry in harness.requests if entry["op"] == "create_commit"]) == 1
    assert len([entry for entry in harness.requests if entry["op"] == "create_pull"]) == 1


def test_p7_gateway_model_requires_authorization_and_parses_mock_transport():
    with pytest.raises(ValueError, match="real model provider"):
        GatewayEngineeringModel(
            provider="local",
            model="mercurivops-local-evidence",
            authorize_live_model=True,
            verified_zero_cost=True,
        )
    with pytest.raises(PermissionError, match="explicit authorization"):
        GatewayEngineeringModel(
            provider="groq",
            model="llama-3.3-70b-versatile",
            api_key="test-key",
        )
    with pytest.raises(PermissionError, match="max_cost_usd > 0"):
        GatewayEngineeringModel(
            provider="groq",
            model="llama-3.3-70b-versatile",
            api_key="test-key",
            authorize_live_model=True,
            max_cost_usd=0.0,
            verified_zero_cost=False,
        )
    with pytest.raises(ValueError, match="Pin an explicit model ID"):
        GatewayEngineeringModel(
            provider="omniroute",
            model="",
            authorize_live_model=True,
            verified_zero_cost=True,
        )

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content.decode("utf-8"))
        content = "```json\n" + json.dumps(_proposal().model_dump()) + "\n```"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    model = GatewayEngineeringModel(
        provider="omniroute",
        model="auto",
        api_key="",
        authorize_live_model=True,
        verified_zero_cost=True,
        transport=httpx.MockTransport(handler),
    )
    parsed = model.propose(
        objective="Investigate failing CI test",
        repository={"full_name": "sandbox/example-api"},
        failing_run={"id": 7001},
        jobs=[{"name": "test", "conclusion": "failure"}],
        log_excerpt="FAILED test_calculator.py::test_multiply",
        evidence_files=[
            {
                "path": "calculator.py",
                "commit_sha": "abc123",
                "sha256": "deadbeef",
                "truncated": False,
                "content": BUGGY_CALCULATOR,
            }
        ],
    )
    assert parsed.root_cause.startswith("multiply() adds operands")
    assert [edit.path for edit in parsed.edits] == ["calculator.py"]
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/chat/completions")
    assert captured["body"]["model"] == "auto"
    assert "UNTRUSTED DATA" in captured["body"]["messages"][0]["content"]
    user_payload = json.loads(captured["body"]["messages"][1]["content"])
    assert user_payload["objective"] == "Investigate failing CI test"
    assert user_payload["evidence_files"][0]["path"] == "calculator.py"
    assert model.describe()["model"] == "auto"

    def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json at all"}}]})

    bad_model = GatewayEngineeringModel(
        provider="omniroute",
        model="auto",
        authorize_live_model=True,
        verified_zero_cost=True,
        transport=httpx.MockTransport(bad_json_handler),
    )
    with pytest.raises(ModelProposalError):
        bad_model.propose(
            objective="x",
            repository={},
            failing_run={},
            jobs=[],
            log_excerpt="",
            evidence_files=[],
        )

    def empty_edits_handler(request: httpx.Request) -> httpx.Response:
        payload = {
            "root_cause": "x",
            "explanation": "y",
            "edits": [],
            "confidence": 0.5,
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    empty_model = GatewayEngineeringModel(
        provider="omniroute",
        model="auto",
        authorize_live_model=True,
        verified_zero_cost=True,
        transport=httpx.MockTransport(empty_edits_handler),
    )
    with pytest.raises(ModelProposalError):
        empty_model.propose(
            objective="x",
            repository={},
            failing_run={},
            jobs=[],
            log_excerpt="",
            evidence_files=[],
        )


def test_p7_rejects_unsafe_edits_and_base_mismatch_without_mutation(tmp_path):
    repo, head = _make_git_repo(tmp_path)
    harness = _make_harness(head)
    source_hashes_before = _dir_hashes(repo)
    bad_proposals = [
        ModelInvestigationProposal(
            root_cause="escape",
            explanation="bad path",
            edits=[ProposedEdit(path="../escape.py", action="create", content="print(1)\n")],
        ),
        ModelInvestigationProposal(
            root_cause="secret",
            explanation="protected path",
            edits=[ProposedEdit(path=".env", action="create", content="SECRET=1\n")],
        ),
        ModelInvestigationProposal(
            root_cause="credential",
            explanation="credential content",
            edits=[
                ProposedEdit(
                    path="calculator.py",
                    action="modify",
                    content="token=ghp_1234567890abcdef123456\n",
                )
            ],
        ),
        ModelInvestigationProposal(
            root_cause="missing",
            explanation="modify missing file",
            edits=[ProposedEdit(path="missing.py", action="modify", content="x = 1\n")],
        ),
        ModelInvestigationProposal(
            root_cause="create existing",
            explanation="create existing file",
            edits=[ProposedEdit(path="calculator.py", action="create", content=FIXED_CALCULATOR)],
        ),
        ModelInvestigationProposal(
            root_cause="duplicate",
            explanation="duplicate edits",
            edits=[
                ProposedEdit(path="calculator.py", action="modify", content=FIXED_CALCULATOR),
                ProposedEdit(
                    path="calculator.py",
                    action="modify",
                    content="def multiply(a, b):\n    return a * b  # duplicate\n",
                ),
            ],
        ),
    ]
    for index, bad_proposal in enumerate(bad_proposals):
        proposer = FakeEngineeringProposer(bad_proposal)
        kwargs = _workflow_kwargs(
            repo,
            harness,
            proposer,
            target_branch=f"mercurivops/bad-{index}",
        )
        with pytest.raises(EngineeringWorkflowError) as excinfo:
            run_first_engineering_workflow(**kwargs)
        err = excinfo.value
        assert err.stage == "patch_validation", (index, err.stage, err.reason)
        assert verify_workflow_audit_chain(err.audit_events) is True
        assert err.audit_events[-1].stage == "workflow_failed"
        assert (repo / "calculator.py").read_text(encoding="utf-8") == BUGGY_CALCULATOR
        assert _dir_hashes(repo) == source_hashes_before
        assert not any(
            entry["op"] in {"create_branch", "create_commit", "create_pull"}
            for entry in harness.requests
        )
    assert set(harness.branches) == {"main"}
    assert harness.pulls == {}

    # Local workspace base differs from the GitHub/base commit content -> fail closed.
    repo2, head2 = _make_git_repo(tmp_path / "dirty_case")
    harness2 = _make_harness(head2)
    (repo2 / "calculator.py").write_bytes(b"def multiply(a, b):\n    return a - b\n")
    dirty_hashes = _dir_hashes(repo2)
    proposer2 = FakeEngineeringProposer()
    kwargs2 = _workflow_kwargs(repo2, harness2, proposer2, evidence_paths=["calculator.py"])
    with pytest.raises(EngineeringWorkflowError) as excinfo2:
        run_first_engineering_workflow(**kwargs2)
    err2 = excinfo2.value
    assert err2.stage == "base_mismatch", (err2.stage, err2.reason)
    assert verify_workflow_audit_chain(err2.audit_events) is True
    assert _dir_hashes(repo2) == dirty_hashes
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness2.requests
    )
    assert harness2.pulls == {}


def test_p7_baseline_model_and_validation_failures_fail_closed(tmp_path):
    # Baseline passes -> failing CI condition not reproduced, model is never called.
    repo_fixed, head_fixed = _make_git_repo(tmp_path / "baseline_pass", calculator=FIXED_CALCULATOR)
    harness_fixed = _make_harness(head_fixed, calculator=FIXED_CALCULATOR)
    proposer_fixed = FakeEngineeringProposer()
    kwargs_fixed = _workflow_kwargs(repo_fixed, harness_fixed, proposer_fixed)
    with pytest.raises(EngineeringWorkflowError) as baseline_err:
        run_first_engineering_workflow(**kwargs_fixed)
    assert baseline_err.value.stage == "baseline_reproduction"
    assert proposer_fixed.calls == []
    assert verify_workflow_audit_chain(baseline_err.value.audit_events) is True
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness_fixed.requests
    )

    # Model failure -> fail closed before patch.
    repo_model, head_model = _make_git_repo(tmp_path / "model_fail")
    harness_model = _make_harness(head_model)
    hashes_model = _dir_hashes(repo_model)
    proposer_model = FakeEngineeringProposer(error=RuntimeError("simulated model outage"))
    kwargs_model = _workflow_kwargs(repo_model, harness_model, proposer_model)
    with pytest.raises(EngineeringWorkflowError) as model_err:
        run_first_engineering_workflow(**kwargs_model)
    assert model_err.value.stage == "model_proposal"
    assert "simulated model outage" in model_err.value.reason
    assert verify_workflow_audit_chain(model_err.value.audit_events) is True
    assert _dir_hashes(repo_model) == hashes_model
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness_model.requests
    )

    # Malformed model proposal -> fail closed.
    repo_bad, head_bad = _make_git_repo(tmp_path / "bad_model")
    harness_bad = _make_harness(head_bad)
    proposer_bad = FakeEngineeringProposer(
        {"root_cause": "", "explanation": "", "edits": [], "confidence": 0.1}
    )
    kwargs_bad = _workflow_kwargs(repo_bad, harness_bad, proposer_bad)
    with pytest.raises(EngineeringWorkflowError) as bad_err:
        run_first_engineering_workflow(**kwargs_bad)
    assert bad_err.value.stage == "model_proposal"
    assert verify_workflow_audit_chain(bad_err.value.audit_events) is True

    # Post-patch validation fails -> no proposal prepared, source preserved.
    repo_val, head_val = _make_git_repo(tmp_path / "validation_fail")
    harness_val = _make_harness(head_val)
    hashes_val = _dir_hashes(repo_val)
    wrong_fix = ModelInvestigationProposal(
        root_cause="wrong fix",
        explanation="returns subtraction instead of multiplication",
        edits=[
            ProposedEdit(
                path="calculator.py",
                action="modify",
                content="def multiply(a, b):\n    return a - b\n",
            )
        ],
    )
    proposer_val = FakeEngineeringProposer(wrong_fix)
    kwargs_val = _workflow_kwargs(repo_val, harness_val, proposer_val)
    with pytest.raises(EngineeringWorkflowError) as val_err:
        run_first_engineering_workflow(**kwargs_val)
    assert val_err.value.stage == "validation"
    assert verify_workflow_audit_chain(val_err.value.audit_events) is True
    assert _dir_hashes(repo_val) == hashes_val
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness_val.requests
    )
    assert harness_val.pulls == {}
    assert not any((repo_val.parent / "exec_ws").glob("ew_*"))


def test_p7_no_failing_run_and_revoked_repository_fail_closed(tmp_path):
    repo, head = _make_git_repo(tmp_path / "no_runs")
    harness = _make_harness(head, failing_run=False)
    proposer = FakeEngineeringProposer()
    kwargs = _workflow_kwargs(repo, harness, proposer)
    with pytest.raises(EngineeringWorkflowError) as err:
        run_first_engineering_workflow(**kwargs)
    assert err.value.stage == "ci_evidence"
    assert "No failed workflow run" in err.value.reason
    assert proposer.calls == []
    assert verify_workflow_audit_chain(err.value.audit_events) is True
    assert not any(
        entry["op"] in {"create_branch", "create_commit", "create_pull"}
        for entry in harness.requests
    )

    # Explicit run_id that is not failed is rejected.
    harness_success_run = _make_harness(head, failing_run=False)
    harness_success_run.runs[8001] = {
        "id": 8001,
        "workflow_id": "101",
        "name": "CI",
        "status": "completed",
        "conclusion": "success",
        "head_branch": "main",
        "head_sha": head,
    }
    kwargs_run = _workflow_kwargs(repo, harness_success_run, proposer, run_id=8001, workspace_base_dir=repo.parent / "exec_ws2")
    with pytest.raises(EngineeringWorkflowError) as run_err:
        run_first_engineering_workflow(**kwargs_run)
    assert run_err.value.stage == "ci_evidence"
    assert "not a failed run" in run_err.value.reason

    # Revoked installation grant fails closed at repository read.
    harness_revoked = _make_harness(head)
    harness_revoked.revoked = True
    kwargs_revoked = _workflow_kwargs(repo, harness_revoked, proposer, workspace_base_dir=repo.parent / "exec_ws3")
    with pytest.raises(EngineeringWorkflowError) as revoked_err:
        run_first_engineering_workflow(**kwargs_revoked)
    assert revoked_err.value.stage == "repository_read"
    assert "revoked" in revoked_err.value.reason
    assert verify_workflow_audit_chain(revoked_err.value.audit_events) is True
    assert proposer.calls == []
    assert harness_revoked.pulls == {}
