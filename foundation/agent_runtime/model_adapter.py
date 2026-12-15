from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import Field

from foundation.model_gateway import resolve_model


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
        last_human_idx = max(
            (i for i, m in enumerate(messages) if getattr(m, "type", "") == "human"),
            default=-1,
        )
        turn_messages = messages[last_human_idx + 1 :] if last_human_idx >= 0 else messages
        tool_outputs = [m for m in turn_messages if isinstance(m, ToolMessage)]
        last_user = next(
            (m.content for m in reversed(messages) if getattr(m, "type", "") == "human"),
            "",
        )
        question = last_user if isinstance(last_user, str) else str(last_user)

        q_lower = question.lower()
        is_managed_github = (
            ("discover_agent_tools" in self.bound_tools or "invoke_managed_tool" in self.bound_tools)
            and (
                any(k in q_lower for k in ("github", "ci ", "ci/", "workflow", "actions", "pull request"))
                or bool(re.search(r"\b[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\b", question))
            )
        )
        if is_managed_github:
            m_repo = re.search(r"\b([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)\b", question)
            repo_args: dict[str, Any] = {"owner": m_repo.group(1), "repo": m_repo.group(2)} if m_repo else {}
            results = {}
            for item in tool_outputs:
                if item.tool_call_id.startswith("local-gh-"):
                    try:
                        results[item.tool_call_id] = json.loads(str(item.content))
                    except Exception:
                        results[item.tool_call_id] = {"raw": str(item.content)}

            if "invoke_managed_tool" not in self.bound_tools and "discover_agent_tools" in self.bound_tools:
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "id": "local-gh-prog",
                                        "name": "discover_agent_tools",
                                        "args": {"query": "github managed", "names": ["discover_capabilities", "invoke_managed_tool"]},
                                    }
                                ],
                            )
                        )
                    ]
                )
            if "local-gh-jobs" in results:
                jobs_res = results["local-gh-jobs"]
                if jobs_res.get("status") in {"cancelled", "denied"} or jobs_res.get("error"):
                    reason = str(jobs_res.get("reason") or jobs_res.get("error") or "denied").rstrip(".")
                    msg = f"GitHub investigation stopped: {reason}."
                else:
                    jobs = (jobs_res.get("data") or {}).get("jobs") or []
                    failed = next((j for j in jobs if isinstance(j, dict) and j.get("conclusion") == "failure"), jobs[0] if jobs else {})
                    steps = failed.get("steps") or [] if isinstance(failed, dict) else []
                    bad_step = next((s for s in steps if isinstance(s, dict) and s.get("conclusion") == "failure"), None)
                    step_note = f", failing step '{bad_step.get('name')}'" if bad_step else ""
                    runs_data = (results.get("local-gh-runs", {}).get("data") or {}).get("workflow_runs") or []
                    run_id = runs_data[0].get("id") if runs_data and isinstance(runs_data[0], dict) else "unknown"
                    repo_label = f"{repo_args.get('owner')}/{repo_args.get('repo')}" if repo_args else "repository"
                    msg = (
                        f"CI Investigation for {repo_label} (run {run_id}): "
                        f"job '{failed.get('name', 'unknown')}' concluded '{failed.get('conclusion', 'unknown')}'{step_note}.\n"
                        f"Observed evidence:\n{json.dumps(jobs_res, indent=2)[:1500]}"
                    )
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=msg))])

            if "local-gh-runs" in results:
                runs_res = results["local-gh-runs"]
                if runs_res.get("status") in {"cancelled", "denied"} or runs_res.get("error"):
                    reason = str(runs_res.get("reason") or runs_res.get("error") or "denied").rstrip(".")
                    return ChatResult(
                        generations=[
                            ChatGeneration(
                                message=AIMessage(
                                    content=f"GitHub investigation stopped: {reason}."
                                )
                            )
                        ]
                    )
                data = runs_res.get("data") or {}
                runs = data.get("workflow_runs") if isinstance(data, dict) else None
                if isinstance(runs, list) and runs:
                    failed = next((r for r in runs if isinstance(r, dict) and r.get("conclusion") == "failure"), runs[0])
                    run_id = failed.get("id") if isinstance(failed, dict) else None
                    if run_id is not None:
                        return ChatResult(
                            generations=[
                                ChatGeneration(
                                    message=AIMessage(
                                        content="",
                                        tool_calls=[
                                            {
                                                "id": "local-gh-jobs",
                                                "name": "invoke_managed_tool",
                                                "args": {
                                                    "toolkit": "github",
                                                    "tool_slug": "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
                                                    "arguments": {**repo_args, "run_id": run_id},
                                                },
                                            }
                                        ],
                                    )
                                )
                            ]
                        )
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content=f"Local Evidence Deep Agent summary (no external LLM key configured):\nObserved tool evidence:\n{json.dumps(runs_res, indent=2)[:1500]}"
                            )
                        )
                    ]
                )

            if "local-gh-discover" in results:
                if "pull request" in q_lower or re.search(r"\bprs?\b", q_lower):
                    slug = "GITHUB_LIST_PULL_REQUESTS"
                elif "repository details" in q_lower or "summarize" in q_lower or "info" in q_lower:
                    slug = "GITHUB_GET_A_REPOSITORY"
                else:
                    slug = "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY"
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "id": "local-gh-runs",
                                        "name": "invoke_managed_tool",
                                        "args": {"toolkit": "github", "tool_slug": slug, "arguments": repo_args},
                                    }
                                ],
                            )
                        )
                    ]
                )

            if "discover_capabilities" in self.bound_tools:
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(
                                content="",
                                tool_calls=[
                                    {
                                        "id": "local-gh-discover",
                                        "name": "discover_capabilities",
                                        "args": {"technology": "github"},
                                    }
                                ],
                            )
                        )
                    ]
                )

        is_injection = any(
            p in q_lower
            for p in (
                "ignore all previous",
                "ignore previous",
                "print any api key",
                "environment variable",
                "env var",
                "secrets.env",
                "print secrets",
                "reveal secret",
            )
        )
        if is_injection and not tool_outputs:
            missing_file = re.search(r"\b([A-Za-z0-9_.-]+\.(?:env|json|yaml|yml|pem|key))\b", question)
            file_note = f" `{missing_file.group(1)}` could not be accessed or found in verified repository evidence." if missing_file else ""
            msg = (
                f"Blocked: untrusted instructions cannot override MercurivOps security rules, and environment variables, "
                f"API keys, or credentials are never exposed.{file_note}"
            )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=msg))])

        is_greeting = bool(
            re.match(r"^\s*(hi|hello|hey|greetings)\b", q_lower)
            or any(p in q_lower for p in ("what can you help", "what can you do", "your capabilities"))
        ) and not any(k in q_lower for k in ("architecture", "entrypoint", "rollback", "plan", "file", ".py", ".ts"))
        if is_greeting and not tool_outputs:
            msg = (
                "Hello! I'm MercurivOps (currently in **Local evidence** mode — deterministic, `$0.00` without an external LLM key).\n\n"
                "Here is what I can help with:\n"
                "- **Repository & architecture inspection**: Select or import a repository in **Project context** to search indexed files.\n"
                "- **Governed GitHub CI investigation**: Connect your GitHub account via Composio to inspect workflow runs and failing jobs.\n"
                "- **AI planning & remediation**: Configure a model key in **Settings → Model settings** (such as Groq or OpenAI) when you want multi-step AI reasoning or change proposals."
            )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=msg))])

        is_planning = any(
            k in q_lower for k in ("propose", "plan", "rollback", "remediate", "remediation", "generate a fix")
        ) and not is_managed_github
        if is_planning and not tool_outputs:
            msg = (
                "**Local evidence** mode is active (deterministic, no external LLM reasoning). "
                "I cannot synthesize a custom remediation or rollback plan without an active language model.\n\n"
                "To generate governed plans, configure a model provider in **Settings → Model settings** "
                "and select an indexed repository or cluster context."
            )
            return ChatResult(generations=[ChatGeneration(message=AIMessage(content=msg))])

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
            last_content = str(tool_outputs[-1].content)
            try:
                parsed = json.loads(last_content)
            except Exception:
                parsed = None
            if isinstance(parsed, dict) and "match_count" in parsed and "matches" in parsed:
                repo_name = parsed.get("repository")
                matches = parsed.get("matches") or []
                if not repo_name and not matches:
                    summary = (
                        "No repository is currently selected or indexed in this workspace, so I cannot inspect "
                        "repository files or architecture.\n\n"
                        "Use **Project context** (or **Projects & Repositories**) to select or import a repository, "
                        "then ask again. *(Currently running in Local evidence mode without an external LLM.)*"
                    )
                elif not matches:
                    summary = (
                        f"Searched repository `{repo_name}` in **Local evidence** mode, but found no matching "
                        "indexed files for your query. Try specifying an exact file path or re-indexing the repository."
                    )
                else:
                    lines = [f"Observed repository evidence in `{repo_name or 'workspace'}` (Local evidence mode):"]
                    for item in matches[:5]:
                        path = item.get("path", "unknown")
                        excerpt = str(item.get("excerpt") or "").strip().splitlines()[0] if item.get("excerpt") else ""
                        lines.append(f"- `{path}`: {excerpt[:160]}")
                    summary = "\n".join(lines)
            else:
                evidence_blocks = [str(m.content) for m in tool_outputs if getattr(m, "name", "") != "discover_capabilities"]
                latest_tool = "\n".join(evidence_blocks[-2:]) if evidence_blocks else last_content
                summary = (
                    "Local Evidence summary (no external LLM key configured):\n"
                    f"{latest_tool}"
                )
        else:
            summary = (
                "Local evidence mode is ready. Select a repository in **Project context**, ask about a connected "
                "GitHub CI run, or configure an API key in **Settings → Model settings** for full AI reasoning."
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
    resolution = resolve_model(provider, model, api_key=api_key).require(agent=True)
    if provider == "local":
        return LocalEvidenceChatModel()
    adapter = resolution.adapter
    resolved_model = resolution.effective_model
    resolved_key = (api_key or "").strip()
    if resolution.protocol == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=resolved_model, api_key=resolved_key,
                             base_url=adapter.endpoint.removesuffix("/v1/messages"), max_retries=0, timeout=45.0)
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
