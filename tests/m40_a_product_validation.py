"""Offline scripted chat and agent models for tests. They never call a provider."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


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
