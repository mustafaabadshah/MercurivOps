from __future__ import annotations

import os
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import Field

from foundation import models


class LocalEvidenceChatModel(BaseChatModel):
    """Deterministic tool-capable BaseChatModel for local-evidence mode when no external key is active."""

    model_name: str = "mercurivops-local-evidence"
    bound_tools: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "mercurivops-local-evidence"

    def bind_tools(self, tools: list[Any], **kwargs: Any) -> LocalEvidenceChatModel:
        names = []
        for tool in tools:
            name = getattr(tool, "name", None) or (tool.get("name") if isinstance(tool, dict) else None)
            if name:
                names.append(str(name))
        return LocalEvidenceChatModel(model_name=self.model_name, bound_tools=names)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        tool_outputs = [m for m in messages if isinstance(m, ToolMessage)]
        last_user = next(
            (m.content for m in reversed(messages) if getattr(m, "type", "") == "human"),
            "",
        )
        question = last_user if isinstance(last_user, str) else str(last_user)

        if not tool_outputs and "retrieve_repository_evidence" in self.bound_tools:
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "id": "local_evidence_1",
                                    "name": "retrieve_repository_evidence",
                                    "args": {"query": question[:400], "limit": 5},
                                }
                            ],
                        )
                    )
                ]
            )

        if tool_outputs:
            latest_tool = tool_outputs[-1].content
            summary = (
                "Local Evidence Deep Agent summary (no external LLM key configured):\n"
                f"Observed tool evidence:\n{latest_tool}"
            )
        else:
            summary = (
                "Local Evidence Deep Agent ready. Configure an API key in Model Settings "
                "or OmniRoute for full multi-step reasoning."
            )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=summary))])


def build_chat_model(
    *,
    provider: str = "local",
    model: str | None = None,
    api_key: str | None = None,
    temperature: float = 0.0,
) -> BaseChatModel:
    """Build the requested model, requiring explicit selection of local evidence mode."""
    adapter = models.PROVIDERS.get(provider)
    if provider == "local":
        return LocalEvidenceChatModel()
    if adapter is None:
        raise ValueError("The requested model provider is unsupported.")

    resolved_key = (api_key or "").strip() or os.getenv(adapter.key_env, "").strip()
    if adapter.requires_key and not resolved_key:
        raise ValueError("Configure credentials for the requested model provider.")

    resolved_model = (
        (model or "").strip()
        or os.getenv(adapter.model_env, "").strip()
        or adapter.default_model
        or (adapter.supported_models[0] if adapter.supported_models else "")
    )
    if not resolved_model:
        raise ValueError("Select a model for the requested provider.")

    endpoint = adapter.endpoint.rstrip("/")
    base_url = endpoint.removesuffix("/chat/completions")
    return ChatOpenAI(
        model=resolved_model,
        api_key=resolved_key or "omniroute-local",
        base_url=base_url,
        temperature=temperature,
        max_retries=0,
        timeout=45.0,
    )
