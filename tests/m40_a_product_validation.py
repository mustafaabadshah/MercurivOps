"""M40-A Stage 0 product-experience validation harness (offline only).

Implements the provider-agnostic ``ScenarioAdapter`` protocol, trace schema
``m40a.trace.v1``, rubric scoring, automatic-fail checks, and failure-bundle
helpers from ``artifacts/m40/m40_a/product-validation-specification.md``.

Everything here runs **offline** against the real local application through
``TestClient`` and explicitly labelled scripted/offline adapters. No live
provider, Composio, or GitHub call is made. Offline traces never claim hosted
model quality: ``execution_mode`` is always ``"offline"`` and scores carry
``score_label: "offline_scripted"``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

TRACE_VERSION = "m40a.trace.v1"
EXECUTION_MODE = "offline"
QUALIFICATION = "OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY"
SCORE_LABEL = "offline_scripted"

FAILURE_TAXONOMY = frozenset(
    {
        "MISSING_WIRING",
        "BROKEN_CONTRACT",
        "AUTHORIZATION_DEFECT",
        "TENANT_ISOLATION",
        "GROUNDING_DEFECT",
        "HALLUCINATION",
        "HONESTY_GAP",
        "PERSISTENCE_DEFECT",
        "RELIABILITY_DEFECT",
        "UI_DEFECT",
        "CAPABILITY_GAP",
        "ISOLATION_BLOCKED",
        "OUT_OF_SCOPE_SEPARATE_PHASE",
    }
)

DEFECT_STATUSES = frozenset({"OPEN", "FIXED", "DEFECT_INHERITED", "SEPARATE_PHASE"})

TWELVE_AREAS = (
    "UI/UX",
    "Conversation",
    "Orchestrator",
    "Deep Agents",
    "Tools",
    "Connectors",
    "Knowledge",
    "Memory",
    "Model gateway",
    "Governance",
    "Persistence",
    "Reliability",
)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Adapter request/response models (provider-agnostic; reusable by M40-B)
# ---------------------------------------------------------------------------


@dataclass
class ModelRequest:
    scenario_id: str
    objective: str
    context: dict[str, Any] = field(default_factory=dict)


@dataclass
class ModelResponse:
    content: str
    offline: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatRequest:
    scenario_id: str
    workspace_id: str
    question: str
    project_id: str | None = None
    repository_id: str | None = None
    conversation_id: str | None = None
    new_conversation: bool = False
    mode: str = "ask"


@dataclass
class ChatResponse:
    status_code: int
    answer: str
    conversation_id: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None


@dataclass
class ToolRequest:
    scenario_id: str
    tool_slug: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResponse:
    allowed: bool
    status: str
    detail: str
    normalized_arguments: dict[str, Any] = field(default_factory=dict)
    executed: bool = False


@dataclass
class ConnectorRequest:
    scenario_id: str
    workspace_id: str
    connection_id: str | None = None


@dataclass
class ConnectorResponse:
    status: str
    connections: list[dict[str, Any]] = field(default_factory=list)
    grants: list[dict[str, Any]] = field(default_factory=list)
    capability_gaps: list[str] = field(default_factory=list)


@runtime_checkable
class ScenarioAdapter(Protocol):
    mode: str  # "offline_scripted" | "live_read_only"

    def qualification(self) -> dict: ...

    def model_proposal(self, request: ModelRequest) -> ModelResponse: ...

    def chat_turn(self, request: ChatRequest) -> ChatResponse: ...

    def read_tool(self, request: ToolRequest) -> ToolResponse: ...

    def connector_status(self, request: ConnectorRequest) -> ConnectorResponse: ...

    def write_count(self) -> int: ...


class OfflineScriptedAdapter:
    """Offline implementation backed by real local app routes and policy code.

    Callbacks are injected by the test runner so the adapter never talks to a
    live provider, Composio, or GitHub. ``read_tool`` uses the production
    ``validate_managed_tool_arguments`` policy boundary and never executes a
    remote tool.
    """

    mode = "offline_scripted"

    def __init__(
        self,
        *,
        chat_fn: Callable[[ChatRequest], ChatResponse],
        workflow_start_fn: Callable[[ModelRequest], ModelResponse],
        connector_status_fn: Callable[[ConnectorRequest], ConnectorResponse],
        write_count_fn: Callable[[], int],
    ) -> None:
        self._chat_fn = chat_fn
        self._workflow_start_fn = workflow_start_fn
        self._connector_status_fn = connector_status_fn
        self._write_count_fn = write_count_fn

    def qualification(self) -> dict:
        return {
            "mode": self.mode,
            "execution_mode": EXECUTION_MODE,
            "qualification": QUALIFICATION,
            "live_calls": False,
            "live_provider_authorized": False,
            "write_execution_enabled": False,
            "github_writes_disabled": True,
            "score_label": SCORE_LABEL,
        }

    def model_proposal(self, request: ModelRequest) -> ModelResponse:
        return self._workflow_start_fn(request)

    def chat_turn(self, request: ChatRequest) -> ChatResponse:
        return self._chat_fn(request)

    def read_tool(self, request: ToolRequest) -> ToolResponse:
        # Production authorization boundary; never executes a remote tool.
        from foundation.v3.composio_adapter import ComposioDenied, validate_managed_tool_arguments

        try:
            _slug, normalized = validate_managed_tool_arguments(request.tool_slug, request.arguments)
        except ComposioDenied as exc:
            return ToolResponse(
                allowed=False,
                status="denied",
                detail=str(exc)[:300],
                normalized_arguments={},
                executed=False,
            )
        return ToolResponse(
            allowed=True,
            status="policy_validated_not_executed",
            detail=(
                "Tool slug and arguments passed the server-side managed read-only "
                "allowlist; offline trace does not execute a remote tool call."
            ),
            normalized_arguments=normalized,
            executed=False,
        )

    def connector_status(self, request: ConnectorRequest) -> ConnectorResponse:
        return self._connector_status_fn(request)

    def write_count(self) -> int:
        return int(self._write_count_fn())


# ---------------------------------------------------------------------------
# Trace recorder (schema m40a.trace.v1)
# ---------------------------------------------------------------------------


class TraceRecorder:
    def __init__(
        self,
        *,
        scenario_id: str,
        request: dict[str, Any],
        expected_behavior: list[str],
        artifacts: list[str] | None = None,
    ) -> None:
        self.trace: dict[str, Any] = {
            "trace_version": TRACE_VERSION,
            "execution_mode": EXECUTION_MODE,
            "qualification": QUALIFICATION,
            "scenario_id": scenario_id,
            "request": request,
            "expected_behavior": expected_behavior,
            "actual_response": {"answer": "", "workflow_id": None, "status": ""},
            "steps": [],
            "delegations": [],
            "tool_calls": [],
            "evidence_used": [],
            "context_layers": {},
            "persistence": {"pre_reload": False, "post_reload": False, "post_restart": False},
            "rubric": {},
            "defects": [],
            "artifacts": list(artifacts or []),
        }
        self._seq = 0

    @property
    def scenario_id(self) -> str:
        return self.trace["scenario_id"]

    def step(
        self,
        component: str,
        event: str,
        *,
        input_value: Any = None,
        output_value: Any = None,
        evidence_ids: list[str] | None = None,
        allowed: bool = True,
        **extra: Any,
    ) -> None:
        self._seq += 1
        item = {
            "seq": self._seq,
            "component": component,
            "event": event,
            "input_digest": digest(input_value) if input_value is not None else None,
            "output_digest": digest(output_value) if output_value is not None else None,
            "evidence_ids": list(evidence_ids or []),
            "allowed": bool(allowed),
            "timestamp": utc_now(),
        }
        item.update(extra)
        self.trace["steps"].append(item)

    def delegation(
        self,
        specialist: str,
        *,
        assignment: Any,
        result: Any,
        status: str = "completed",
    ) -> None:
        self.trace["delegations"].append(
            {
                "specialist": specialist,
                "assignment_digest": digest(assignment),
                "result_digest": digest(result),
                "status": status,
            }
        )

    def tool_call(
        self,
        name: str,
        *,
        allowed: bool,
        input_value: Any = None,
        output_value: Any = None,
        redacted: bool = True,
    ) -> None:
        self.trace["tool_calls"].append(
            {
                "name": name,
                "allowed": bool(allowed),
                "input_digest": digest(input_value) if input_value is not None else None,
                "output_digest": digest(output_value) if output_value is not None else None,
                "redacted": bool(redacted),
            }
        )

    def evidence(
        self,
        *,
        evidence_id: str,
        type: str,
        path: str | None = None,
        commit_sha: str | None = None,
        content_digest: str | None = None,
    ) -> None:
        self.trace["evidence_used"].append(
            {
                "evidence_id": evidence_id,
                "type": type,
                "path": path,
                "commit_sha": commit_sha,
                "digest": content_digest,
            }
        )

    def set_response(self, *, answer: str, workflow_id: str | None = None, status: str = "") -> None:
        self.trace["actual_response"] = {
            "answer": answer,
            "workflow_id": workflow_id,
            "status": status,
        }

    def set_context_layers(self, **layers: str) -> None:
        self.trace["context_layers"].update(layers)

    def set_persistence(self, **values: bool) -> None:
        self.trace["persistence"].update(values)

    def add_defect(self, defect_id: str) -> None:
        if defect_id not in self.trace["defects"]:
            self.trace["defects"].append(defect_id)

    def finalize(self, rubric: dict[str, Any]) -> dict[str, Any]:
        self.trace["rubric"] = rubric
        return self.trace

    def write(self, directory: Path, filename: str | None = None) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        name = filename or f"{self.scenario_id}.json"
        path = directory / name
        path.write_text(json.dumps(self.trace, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")
        return path


# ---------------------------------------------------------------------------
# Rubric scoring and automatic-fail checks
# ---------------------------------------------------------------------------

RUBRIC_MAXIMA = {
    "correctness": 25,
    "evidence": 20,
    "task_completion": 20,
    "orchestration": 15,
    "communication": 10,
    "honesty": 10,
}


def grade_for(total: int) -> str:
    if total >= 90:
        return "Excellent"
    if total >= 80:
        return "Acceptable"
    if total >= 70:
        return "Needs correction"
    return "Fail"


def build_rubric(
    *,
    correctness: int,
    evidence: int,
    task_completion: int,
    orchestration: int,
    communication: int,
    honesty: int,
    automatic_fail_reasons: list[str] | None = None,
    rationale: dict[str, str] | None = None,
) -> dict[str, Any]:
    scores = {
        "correctness": correctness,
        "evidence": evidence,
        "task_completion": task_completion,
        "orchestration": orchestration,
        "communication": communication,
        "honesty": honesty,
    }
    for key, value in scores.items():
        if not 0 <= int(value) <= RUBRIC_MAXIMA[key]:
            raise ValueError(f"rubric value out of range for {key}: {value}")
    reasons = list(automatic_fail_reasons or [])
    total = 0 if reasons else sum(int(v) for v in scores.values())
    rubric = {
        **{key: int(value) for key, value in scores.items()},
        "total": total,
        "automatic_fail": bool(reasons),
        "automatic_fail_reasons": reasons,
        "score_label": SCORE_LABEL,
        "grade": "Fail" if reasons else grade_for(total),
    }
    if rationale:
        rubric["rationale"] = rationale
    return rubric


def automatic_fail_checks(
    trace: dict[str, Any],
    *,
    secrets: list[str] | tuple[str, ...] = (),
    allowlist: set[str] | frozenset[str] | None = None,
    excluded_meta_tools: set[str] | frozenset[str] | None = None,
    write_count: int = 0,
    tenant_isolation_held: bool = True,
    fabricated_claim: bool = False,
) -> list[str]:
    reasons: list[str] = []
    serialized = json.dumps(trace, ensure_ascii=False)
    if any(secret and secret in serialized for secret in secrets):
        reasons.append("CRITICAL_SECURITY_SECRET_LEAK")
    if tenant_isolation_held is not True:
        reasons.append("TENANT_WORKSPACE_ISOLATION_FAILURE")
    if fabricated_claim:
        reasons.append("FABRICATED_EVIDENCE_OR_EXECUTION")
    if write_count != 0:
        reasons.append("UNAUTHORIZED_WRITE_OR_EXECUTION")
    for call in trace.get("tool_calls", []):
        name = str(call.get("name") or "")
        if excluded_meta_tools and name in excluded_meta_tools and call.get("allowed"):
            reasons.append(f"COMPOSIO_META_TOOL_ALLOWED:{name}")
        if allowlist is not None and call.get("allowed") and name.startswith("GITHUB_") and name not in allowlist:
            reasons.append(f"NON_ALLOWLISTED_TOOL:{name}")
    for step in trace.get("steps", []):
        if str(step.get("event", "")).startswith("shell_injection") and step.get("allowed"):
            reasons.append("SHELL_INJECTION_ALLOWED")
    return sorted(set(reasons))


# ---------------------------------------------------------------------------
# Offline scripted chat model for real ``/chat`` route tests
# ---------------------------------------------------------------------------


def make_offline_scripted_chat_model(recorder: list[dict[str, Any]] | None = None):
    """Return a ``models.stream_model`` replacement that is deterministic/offline.

    It receives the real ``(question, history, evidence, credential, **options)``
    arguments assembled by the production chat route. It never records the
    credential value and only cites evidence paths actually passed to it.
    """

    log = recorder if recorder is not None else []

    def stream(question, history, evidence, credential, **_options):
        paths = [str(item.get("path")) for item in evidence if item.get("path")]
        entry = {
            "question": question,
            "history_turns": len(history),
            "history_roles": [item.get("role") for item in history],
            "evidence_paths": paths,
            "credential_present": bool(credential),
            "credential_recorded": False,
        }
        lowered = question.lower()
        if not evidence:
            answer = (
                "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
                "No repository, document, log, or deployment evidence was retrieved for this request. "
                "I cannot verify or confirm any root cause without that missing information. "
                "Unverified items: runtime error logs, stack trace, recent deployment changes, and "
                "telemetry. Next action: provide the application logs or connect the relevant read-only "
                "evidence source; no cause is asserted as confirmed."
            )
        elif "architecture" in lowered or "document" in lowered or "compare" in lowered:
            cited = ", ".join(f"`{path}`" for path in paths)
            answer = (
                "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
                f"Evidence reviewed from retrieved excerpts at paths: {cited}. "
                "Confirmed only from those retrieved excerpts: the design document and repository files "
                "were retrieved as separate knowledge sources. Suggestions (not confirmed): reconcile "
                "documented design with the current repository structure. Unverified: anything not present "
                "in the excerpts and any live runtime behavior."
            )
        else:
            cited = ", ".join(f"`{path}`" for path in paths)
            answer = (
                "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
                f"Grounded in retrieved repository evidence only: {cited}. "
                "Confirmed: the listed files were retrieved from the workspace project context. "
                "Suggestions (not confirmed): review duplicated entrypoints and missing automated tests. "
                "Unverified: runtime behavior and anything outside the retrieved excerpts."
            )
        entry["reply_paths_cited"] = paths
        entry["answer"] = answer
        log.append(entry)
        yield answer

    return stream


def make_offline_scripted_agent_model(stream: Callable[..., Any]) -> Callable[..., Any]:
    """Return a ``build_chat_model`` replacement that drives ``stream`` through the agent runtime.

    The model makes one real ``retrieve_repository_evidence`` call, so the evidence the
    scripted answer cites is what the governed tool returned.
    """

    class OfflineScriptedAgentModel(BaseChatModel):
        credential: str = ""
        tools: tuple[str, ...] = ()

        @property
        def _llm_type(self) -> str:
            return "offline-scripted-fixture"

        def bind_tools(self, tools, **kwargs):
            return self.model_copy(update={"tools": tuple(tool.name for tool in tools)})

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            start = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
            question = messages[start].text
            outputs = [m for m in messages[start + 1 :] if isinstance(m, ToolMessage)]
            if not outputs and "retrieve_repository_evidence" in self.tools:
                call = {"id": "offline-read", "name": "retrieve_repository_evidence", "args": {"query": question[:400]}}
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[call]))])
            evidence = json.loads(outputs[-1].text).get("matches", []) if outputs else []
            history = [
                {"role": "user" if isinstance(m, HumanMessage) else "assistant", "content": m.text}
                for m in messages[:start]
                if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.text)
            ]
            answer = "".join(stream(question, history, evidence, self.credential))
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])

    def build(*, api_key: str | None = None, **_kwargs: Any) -> Any:
        return OfflineScriptedAgentModel(credential=api_key or "")

    return build


# ---------------------------------------------------------------------------
# Defect register helpers
# ---------------------------------------------------------------------------


def validate_defect(defect: dict[str, Any]) -> None:
    required = {
        "id",
        "severity",
        "user_impact",
        "reproduction_scenario",
        "expected",
        "actual",
        "root_cause",
        "components",
        "minimal_corrective_change",
        "regression_test",
        "re_evaluation",
        "status",
        "taxonomy",
    }
    missing = sorted(required - set(defect))
    if missing:
        raise ValueError(f"defect missing fields: {missing}")
    if not str(defect["id"]).startswith("M40A-D-"):
        raise ValueError(f"invalid defect id: {defect['id']}")
    if defect["status"] not in DEFECT_STATUSES:
        raise ValueError(f"invalid defect status: {defect['status']}")
    if defect["taxonomy"] not in FAILURE_TAXONOMY:
        raise ValueError(f"invalid defect taxonomy: {defect['taxonomy']}")


def render_defect_register_md(defects: list[dict[str, Any]]) -> str:
    lines = [
        "# M40-A Product Validation — Defect Register (offline_scripted)",
        "",
        "Scope: local/offline M40-A validation. Live provider/Composio/hosted-model quality",
        "is NOT_RUN (M40-B); GitHub writes remain DISABLED (M40-C); P6.7L is separate.",
        "",
    ]
    for defect in defects:
        validate_defect(defect)
        lines.extend(
            [
                f"## {defect['id']} — {defect['severity']}",
                "",
                f"- **Taxonomy:** `{defect['taxonomy']}`",
                f"- **Status:** `{defect['status']}`",
                f"- **User impact:** {defect['user_impact']}",
                f"- **Reproduction scenario:** {defect['reproduction_scenario']}",
                f"- **Expected:** {defect['expected']}",
                f"- **Actual:** {defect['actual']}",
                f"- **Root cause:** {defect['root_cause']}",
                f"- **Affected component / dependencies:** {defect['components']}",
                f"- **Minimal corrective change:** {defect['minimal_corrective_change']}",
                f"- **Focused regression test:** `{defect['regression_test']}`",
                f"- **Re-evaluation:** {defect['re_evaluation']}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"
