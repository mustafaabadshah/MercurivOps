"""Deterministic offline chat models shared by migrated /chat route tests.

These models are injected through ``foundation.agent_runtime.runtime.build_chat_model``
so tests exercise the canonical Deep Agents runtime instead of the removed legacy
direct ``models.stream_model`` path. Nothing here performs network calls.
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field


def _last_human(messages: list[BaseMessage]) -> tuple[str, int]:
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if getattr(message, "type", "") == "human":
            content = message.content
            text = content if isinstance(content, str) else str(content)
            return text, index
    return "", -1


def _prior_history(messages: list[BaseMessage], last_human_index: int) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for message in messages[: max(0, last_human_index)]:
        kind = getattr(message, "type", "")
        content = getattr(message, "content", "")
        if not isinstance(content, str) or not content.strip():
            continue
        if kind == "human":
            history.append({"role": "user", "content": content})
        elif kind == "ai":
            history.append({"role": "assistant", "content": content})
    return history


class ScriptedReplyChatModel(BaseChatModel):
    """Single-turn deterministic reply model with optional recording/failure."""

    model_name: str = "scripted-fixture-reply"
    answer: str = "Scripted fixture reply."
    echo_prefix: str | None = None
    fail: bool = False
    fail_message: str = "Fixture stream interrupted"
    fail_kind: str = "value_error"
    record: list[dict[str, Any]] = Field(default_factory=list)
    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted-fixture-reply"

    def bind_tools(self, tools: list[Any], **kwargs: Any) -> ScriptedReplyChatModel:
        names = []
        for tool in tools:
            name = getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None)
            if name:
                names.append(str(name))
        return self.model_copy(update={"bound_tool_names": names, "record": self.record})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        question, last_human_idx = _last_human(messages)
        history = _prior_history(messages, last_human_idx)
        self.record.append({
            "question": question,
            "history": history,
            "history_turns": len(history),
            "history_roles": [item["role"] for item in history],
            "bound_tool_names": list(self.bound_tool_names),
        })
        if self.fail:
            if self.fail_kind == "provider_error":
                from foundation import models
                raise models.ProviderError(self.fail_message)
            if self.fail_kind == "runtime_error":
                raise RuntimeError(self.fail_message)
            raise ValueError(self.fail_message)
        if self.echo_prefix is not None:
            answer = self.echo_prefix + question
        else:
            answer = self.answer
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])


def offline_validation_answer(question: str, paths: list[str]) -> str:
    lowered = question.lower()
    if not paths:
        return (
            "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
            "No repository, document, log, or deployment evidence was retrieved for this request. "
            "I cannot verify or confirm any root cause without that missing information. "
            "Unverified items: runtime error logs, stack trace, recent deployment changes, and "
            "telemetry. Next action: provide the application logs or connect the relevant read-only "
            "evidence source; no cause is asserted as confirmed."
        )
    cited = ", ".join(f"`{path}`" for path in paths)
    if "architecture" in lowered or "document" in lowered or "compare" in lowered:
        return (
            "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
            f"Evidence reviewed from retrieved excerpts at paths: {cited}. "
            "Confirmed only from those retrieved excerpts: the design document and repository files "
            "were retrieved as separate knowledge sources. Suggestions (not confirmed): reconcile "
            "documented design with the current repository structure. Unverified: anything not present "
            "in the excerpts and any live runtime behavior."
        )
    return (
        "Offline scripted validation response (OFFLINE_SCRIPTED_ONLY_NOT_LIVE_MODEL_QUALITY). "
        f"Grounded in retrieved repository evidence only: {cited}. "
        "Confirmed: the listed files were retrieved from the workspace project context. "
        "Suggestions (not confirmed): review duplicated entrypoints and missing automated tests. "
        "Unverified: runtime behavior and anything outside the retrieved excerpts."
    )


class OfflineValidationChatModel(BaseChatModel):
    """Tool-using deterministic model for the M40-A offline validation scenarios.

    It retrieves evidence through the governed ``retrieve_repository_evidence`` tool
    and records the same compatibility fields the historical harness asserted.
    """

    model_name: str = "offline-scripted-fixture"
    recorder: list[dict[str, Any]] = Field(default_factory=list)
    bound_tool_names: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "offline-scripted-fixture"

    def bind_tools(self, tools: list[Any], **kwargs: Any) -> OfflineValidationChatModel:
        names = []
        for tool in tools:
            name = getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None)
            if name:
                names.append(str(name))
        return self.model_copy(update={"bound_tool_names": names, "recorder": self.recorder})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        question, last_human_idx = _last_human(messages)
        turn_messages = messages[last_human_idx + 1:] if last_human_idx >= 0 else messages
        tool_outputs = {
            message.tool_call_id: message
            for message in turn_messages
            if isinstance(message, ToolMessage) and message.tool_call_id.startswith("offline-retrieve-")
        }
        output = tool_outputs.get("offline-retrieve-1")
        if output is None and "retrieve_repository_evidence" in self.bound_tool_names:
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "id": "offline-retrieve-1",
                                    "name": "retrieve_repository_evidence",
                                    "args": {"query": question[:400], "limit": 5},
                                }
                            ],
                        )
                    )
                ]
            )
        paths: list[str] = []
        if output is not None:
            try:
                parsed = json.loads(str(output.content))
            except Exception:
                parsed = {}
            if isinstance(parsed, dict) and parsed.get("status") == "ok":
                for item in parsed.get("matches") or []:
                    if isinstance(item, dict) and item.get("path"):
                        paths.append(str(item["path"]))
        history = _prior_history(messages, last_human_idx)
        answer = offline_validation_answer(question, paths)
        self.recorder.append({
            "question": question,
            "history_turns": len(history),
            "history_roles": [item["role"] for item in history],
            "evidence_paths": paths,
            "credential_present": True,
            "credential_recorded": False,
            "reply_paths_cited": list(paths),
            "answer": answer,
        })
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=answer))])
