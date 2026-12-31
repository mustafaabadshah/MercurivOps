from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import subtract_usage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import Field

from foundation.model_gateway import resolve_model


def _status_text(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("status") or value.get("result") or value.get("verdict") or value.get("state") or "").strip()
    if value is None:
        return ""
    return str(value).strip()


def _verification_note(verify_result: Any) -> str:
    if not isinstance(verify_result, dict):
        return ""
    status = str(verify_result.get("status") or verify_result.get("legacy_status") or "unknown")
    checks = [
        f"{c.get('name')}={c.get('status')}"
        for c in (verify_result.get("checks") or [])
        if isinstance(c, dict)
    ]
    note = f"\n\nVerification ({status}): " + ("; ".join(checks)[:600] if checks else "no checks recorded")
    unverified = verify_result.get("unverified_claims") or []
    if unverified:
        note += "\nUnverified claims: " + "; ".join(str(x) for x in unverified[:5])
    reasons = verify_result.get("reasons") or []
    if reasons and status != "verified":
        note += "\nVerification reasons: " + "; ".join(str(x) for x in reasons[:3])[:400]
    return note


def _tool_call(call_id: str, name: str, args: dict[str, Any]) -> ChatResult:
    return ChatResult(
        generations=[
            ChatGeneration(
                message=AIMessage(
                    content="",
                    tool_calls=[{"id": call_id, "name": name, "args": args}],
                )
            )
        ]
    )


def _deterministic_ci_summary(wf: dict[str, Any]) -> str:
    repo = wf.get("repository") if isinstance(wf.get("repository"), dict) else {}
    evidence = wf.get("evidence") if isinstance(wf.get("evidence"), dict) else {}
    failing = evidence.get("failing_run") if isinstance(evidence.get("failing_run"), dict) else {}
    jobs = [j for j in (evidence.get("jobs") or []) if isinstance(j, dict)]
    job = next((j for j in jobs if str(j.get("conclusion") or "").lower() in {"failure", "failed", "timed_out"}), jobs[0] if jobs else {})
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    bad_step = next((s for s in steps if isinstance(s, dict) and str(s.get("conclusion") or "").lower() in {"failure", "failed"}), None)
    proposed = wf.get("proposed_correction") if isinstance(wf.get("proposed_correction"), dict) else {}
    proposed_raw = wf.get("proposed_changes") if isinstance(wf.get("proposed_changes"), dict) else {}
    validation = wf.get("validation") if isinstance(wf.get("validation"), dict) else {}
    patch_validation = proposed.get("patch_validation") or validation.get("patch") or {}
    repo_name = repo.get("full_name") or repo.get("repository_full_name") or "repository"
    commit = repo.get("base_commit") or failing.get("head_sha") or "unknown"
    run_id = failing.get("id") or failing.get("id_text") or "unknown"
    job_id = job.get("job_id") or job.get("id") or "unknown"
    job_conclusion = str(job.get("conclusion") or "unknown")
    step_name = bad_step.get("name") if bad_step else None
    lines = [
        "Local evidence mode (deterministic; no external LLM key configured).",
        "",
        f"CI investigation for {repo_name} (commit {str(commit)[:12]}, workflow run {run_id}, job {job_id} "
        f"conclusion '{job_conclusion}'"
        + (f", failing step '{step_name}'" if step_name else "")
        + ").",
    ]
    if wf.get("workflow_id"):
        lines.append(f"Workflow: {wf.get('workflow_id')} (status {wf.get('status')}).")
    provenance = wf.get("evidence_provenance") if isinstance(wf.get("evidence_provenance"), dict) else {}
    if not provenance:
        provenance = evidence.get("provenance") if isinstance(evidence.get("provenance"), dict) else {}
    prov_bits = []
    for key in ("source", "retrieval_source", "log_retrieval_source"):
        val = provenance.get(key)
        if val is None:
            val = evidence.get(key)
        if val:
            prov_bits.append(f"{key}={val}")
    if prov_bits:
        lines.append("Evidence provenance: " + ", ".join(prov_bits) + ".")
    excerpt = str(evidence.get("log_excerpt") or "").strip()
    if excerpt:
        lines.append("Log evidence excerpt:\n" + excerpt[:900])
    elif evidence.get("log_available") is False or evidence.get("log_retrieval_source") == "unavailable":
        lines.append("Log evidence: unavailable — explicit CI-log capability gap recorded; no silent fallback was used.")
    diagnosis_obj = wf.get("diagnosis") if isinstance(wf.get("diagnosis"), dict) else {}
    diag_validation = (
        proposed_raw.get("diagnosis_validation")
        or diagnosis_obj.get("validation")
        or validation.get("diagnosis")
        or {}
    )
    diag_status = _status_text(diag_validation)
    root_cause = proposed.get("root_cause") or diagnosis_obj.get("root_cause") or diagnosis_obj.get("likely_root_cause")
    if root_cause:
        label = (
            "evidence-validated"
            if diag_status.lower() in {"validated", "passed", "valid", "ok", "verified", "success"}
            else (f"validation={diag_status}" if diag_status else "evidence-grounded")
        )
        lines.append(f"Diagnosis ({label}): {root_cause}")
    if diag_status:
        lines.append(f"Diagnosis validation: {diag_status}.")
    edits = proposed.get("proposed_edits") or []
    if edits:
        paths = [str(e.get("path") or e.get("file") or "file") if isinstance(e, dict) else str(e) for e in edits[:8]]
        lines.append("Proposed correction (not executed): " + ", ".join(paths))
    pv_status = _status_text(patch_validation.get("status") if isinstance(patch_validation, dict) else patch_validation)
    if not pv_status:
        pv_status = _status_text(patch_validation)
    if pv_status:
        lines.append(f"Isolated validation: {pv_status} (write_execution_enabled=false).")
    if wf.get("plan_id") or wf.get("plan_revision"):
        lines.append(
            f"Plan id={wf.get('plan_id')} revision={wf.get('plan_revision')} digest={wf.get('plan_digest')} "
            "— decision-only review; execution_permitted=false."
        )
    gaps = wf.get("evidence_gaps") or evidence.get("evidence_gaps") or []
    uncertainties = wf.get("uncertainties") or []
    notes = [str(x) for x in list(gaps)[:3] + list(uncertainties)[:3] if x]
    if notes:
        lines.append("Uncertainties / evidence gaps:\n- " + "\n- ".join(notes))
    lines.append(
        "Next action: review the decision-only plan in chat. No branch, pull request, or repository write was attempted "
        "(P7_1_WRITE_EXECUTION_DISABLED)."
    )
    return "\n".join(lines)


class LocalEvidenceChatModel(BaseChatModel):
    """Deterministic tool-capable BaseChatModel for local-evidence mode when no external key is active."""

    model_name: str = "mercurivops-local-evidence"
    bound_tools: list[str] = Field(default_factory=list)
    deterministic: bool = True
    model_mode: str = "local_evidence"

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

        # Deterministic P7 CI investigation vertical slice in local-evidence mode.
        # Only activates when the governed workflow tool is bound; otherwise the
        # legacy managed-GitHub fixture flow below remains available for tests
        # and fixtures that do not configure the P7 workflow dependency.
        workflow_bound = "run_ci_investigation_workflow" in self.bound_tools
        wants_ci_investigation = workflow_bound and bool(
            re.search(r"\b(ci|pipeline|workflow|actions|workflow\s+run)\b", q_lower)
            and re.search(r"\b(fail|failed|failing|failure|investigate|why|debug|diagnose|triage)\b", q_lower)
        )
        if wants_ci_investigation:
            by_id: dict[str, str] = {}
            for item in tool_outputs:
                cid = str(getattr(item, "tool_call_id", "") or "")
                if cid.startswith(("local-ci-", "local-m41-")):
                    by_id[cid] = str(item.content)

            def parsed(cid: str) -> dict[str, Any]:
                raw = by_id.get(cid)
                if not raw:
                    return {}
                try:
                    value = json.loads(raw)
                    return value if isinstance(value, dict) else {"raw": value}
                except Exception:
                    return {"raw": raw}

            if "task" in self.bound_tools:
                # Supervisor: progressive discovery -> delegate to cicd_engineer -> independent verification.
                if "discover_agent_tools" in self.bound_tools and "local-m41-discover" not in by_id:
                    return _tool_call("local-m41-discover", "discover_agent_tools", {
                        "query": "ci investigation workflow github verify evidence",
                        "names": [
                            "run_ci_investigation_workflow",
                            "verify_task_evidence",
                            "discover_capabilities",
                            "retrieve_repository_evidence",
                        ],
                    })
                if "discover_capabilities" in self.bound_tools and "local-m41-cap" not in by_id:
                    return _tool_call("local-m41-cap", "discover_capabilities", {"technology": "github"})
                if "local-m41-delegate" not in by_id:
                    desc = question[:1800] or "Investigate the failing CI run and prepare a minimal verified fix."
                    return _tool_call("local-m41-delegate", "task", {
                        "description": desc,
                        "subagent_type": "cicd_engineer",
                    })
                delegate_text = by_id.get("local-m41-delegate", "").strip()
                if not delegate_text:
                    delegate_text = "Delegated CI investigation returned no evidence summary."
                if "verify_task_evidence" in self.bound_tools and "local-m41-verify" not in by_id:
                    return _tool_call("local-m41-verify", "verify_task_evidence", {
                        "claimed_summary": delegate_text[:4000],
                    })
                verification_note = _verification_note(parsed("local-m41-verify"))
                return ChatResult(
                    generations=[
                        ChatGeneration(
                            message=AIMessage(content=(delegate_text + verification_note)[:8000])
                        )
                    ]
                )

            # Specialist (e.g. cicd_engineer): call the governed P7 CI workflow directly.
            if "local-ci-workflow" not in by_id:
                args = {"objective": question[:1900] or "Investigate the failing CI run and prepare a minimal verified fix."}
                run_match = re.search(r"\b(?:run(?:\s+id)?|job)?\s*#?\s*([1-9][0-9]{5,63})\b", question)
                if run_match:
                    args["run_id"] = run_match.group(1)
                return _tool_call("local-ci-workflow", "run_ci_investigation_workflow", args)
            wf = parsed("local-ci-workflow")
            if isinstance(wf, dict) and str(wf.get("status") or "").lower() in {
                "blocked", "unavailable", "failed", "cancelled"
            } and not wf.get("workflow_id"):
                reason = str(wf.get("reason") or "CI investigation could not be started.")
                code = f" [{wf.get('code')}]" if wf.get("code") else ""
                if str(wf.get("status") or "").lower() == "cancelled":
                    message = (
                        "Local evidence mode (deterministic; no external LLM key configured).\n\n"
                        f"CI investigation cancelled{code}: {reason}\n\n"
                        "No repository write was attempted (write_execution_enabled=false)."
                    )
                else:
                    message = (
                        "Local evidence mode (deterministic; no external LLM key configured).\n\n"
                        f"CI investigation could not be completed{code}: {reason}\n\n"
                        "No repository write was attempted (write_execution_enabled=false)."
                    )
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=message))])
            claimed = _deterministic_ci_summary(wf if isinstance(wf, dict) else {})
            if "verify_task_evidence" in self.bound_tools and "local-ci-verify" not in by_id:
                return _tool_call("local-ci-verify", "verify_task_evidence", {
                    "claimed_summary": claimed[:4000],
                })
            verification_note = _verification_note(parsed("local-ci-verify"))
            return ChatResult(
                generations=[
                    ChatGeneration(
                        message=AIMessage(content=(claimed + verification_note)[:8000])
                    )
                ]
            )

        # Discovery is tried once. If it did not yield the managed tool, managed GitHub is not
        # available in this turn and the ordinary repository evidence path applies.
        discovery_tried = any(item.tool_call_id == "local-gh-prog" for item in tool_outputs)
        is_managed_github = (
            ("invoke_managed_tool" in self.bound_tools
             or ("discover_agent_tools" in self.bound_tools and not discovery_tried))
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

        tool_outputs = [item for item in tool_outputs if item.tool_call_id != "local-gh-prog"]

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
                    indexed = [str(path) for path in (parsed.get("indexed_paths") or [])]
                    if indexed:
                        summary += "\n\nIndexed files (not searched further):\n" + "\n".join(f"- `{path}`" for path in indexed)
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


class OwnServerChat(ChatOpenAI):
    """A named server may refuse fields it does not know, so the reply limit keeps its plain name."""

    def _get_request_payload(self, input_, *, stop=None, **kwargs):
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
        return payload

    def _stream(self, *args, **kwargs):
        told = None
        for chunk in super()._stream(*args, **kwargs):
            told = _only_new_tokens(chunk.message, told)
            yield chunk

    async def _astream(self, *args, **kwargs):
        told = None
        async for chunk in super()._astream(*args, **kwargs):
            told = _only_new_tokens(chunk.message, told)
            yield chunk


def _only_new_tokens(message, told):
    """Some servers send the running total with every piece. The pieces are added up later, so each keeps only what is new."""
    total = getattr(message, "usage_metadata", None)
    if total is None:
        return told
    message.usage_metadata = subtract_usage(total, told)
    return total


def build_chat_model(
    *,
    provider: str = "local",
    model: str | None = None,
    api_key: str | None = None,
    temperature: float = 0.0,
    adapter=None,
) -> BaseChatModel:
    """Build the requested model, requiring explicit selection of local evidence mode."""
    resolution = resolve_model(provider, model, api_key=api_key, adapter=adapter).require(agent=True)
    if provider == "local":
        return LocalEvidenceChatModel()
    adapter = resolution.adapter
    resolved_model = resolution.effective_model
    resolved_key = (api_key or "").strip()
    if resolution.protocol == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=resolved_model, api_key=resolved_key,
                             base_url=adapter.endpoint.removesuffix("/v1/messages"), max_retries=2, timeout=45.0)
    endpoint = adapter.endpoint.rstrip("/")
    base_url = endpoint.removesuffix("/chat/completions")
    effective_key = resolved_key
    is_router_gateway = not adapter.requires_key
    if not effective_key and is_router_gateway:
        import os
        effective_key = os.getenv(adapter.key_env, "").strip() or "omniroute-local"
    options = {"timeout": 30.0 if is_router_gateway else 45.0}
    client = ChatOpenAI
    if provider == "custom":
        # A named server gets the plain chat API, never a redirect, and time for models that think first.
        import httpx
        client = OwnServerChat
        # Replies are streamed, and a named server reports the tokens used only when asked to.
        options = {"timeout": float(adapter.timeout), "use_responses_api": False, "stream_usage": True,
                   "http_client": httpx.Client(follow_redirects=False),
                   "http_async_client": httpx.AsyncClient(follow_redirects=False)}
    return client(
        model=resolved_model,
        api_key=effective_key,
        base_url=base_url,
        temperature=temperature,
        max_retries=1 if is_router_gateway else 2,
        **options,
    )
