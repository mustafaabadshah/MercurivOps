"""Progressive schema disclosure through maintained LangChain middleware.

All executable tools remain typed and registered with the framework. Disclosure
is relevance, never authority: existing wrappers still revalidate every call.
"""
import hashlib
import json
import re
import threading
from typing import Annotated

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from langchain_core.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field

CORE = {"retrieve_repository_evidence", "inspect_repository_stack", "diagnose_ci_iac_k8s"}
DISCOVERY = "discover_agent_tools"
FRAMEWORK = {"task", "read_file"}


class ProgressiveTools(AgentMiddleware):
    def __init__(self, ctx, registered, *, broad=False):
        self.ctx, self.registered, self.broad = ctx, registered, broad
        self.disclosed = []
        self.lock = threading.RLock()
        self.measurements = []
        self.filtered_by_context = False

        @tool
        def discover_agent_tools(query: Annotated[str, Field(max_length=200)] = "",
                                 names: Annotated[list[str], Field(max_length=4)] | None = None,
                                 offset: Annotated[int, Field(ge=0, le=1000)] = 0) -> str:
            """Find scoped typed engineering tools by objective or exact name; page with offset. Returns at most four tools, then their schemas become callable."""
            self.check_authority()
            tokens = set(re.findall(r"[a-z0-9]+", query.lower()))
            available = self.available()
            candidates = [name for name in available if not names or name in names]
            candidates.sort(key=lambda name: (-len(tokens & set(re.findall(
                r"[a-z0-9]+", name.lower() + " " + available[name].description.lower()))), name))
            selected = candidates[offset:offset + 4]
            with self.lock:
                self.disclosed = selected
            # The framework supplies exact schemas on the next request, avoiding
            # duplicate full schemas in both tool output and request.tools.
            return json.dumps({"tools": [{"name": name, "description": available[name].description[:240]}
                                         for name in selected], "next_offset": offset + 4 if offset + 4 < len(candidates) else None})

        self.tool = discover_agent_tools

    def check_authority(self):
        if self.ctx.run_control:
            self.ctx.run_control.check(force=True)
        if self.ctx.current_kill_switch() == "emergency_halt" or (
            self.ctx.authority_fn is not None and not self.ctx.authority_fn()
        ):
            raise PermissionError("Current run access is unavailable.")

    def available(self):
        result = dict(self.registered)
        if self.ctx.repo_revoked:
            for name in CORE:
                result.pop(name, None)
        # Scoped connector descriptors disappear when every captured offer has
        # been revoked. Invocation still applies its exact current grant policy.
        if self.ctx.connector_reads and not any(offer.available() for offer in self.ctx.connector_reads.values()):
            for name in ("discover_connector_reads", "inspect_connector_read", "invoke_connector_read", "propose_connector_mutation"):
                result.pop(name, None)
        return result

    def prepare_model_request(self, request):
        self.check_authority()
        available = self.available()
        with self.lock:
            selected = set(available) if self.broad else CORE | set(self.disclosed)
        selected &= set(available)
        selected |= {DISCOVERY} | FRAMEWORK
        # Intersect with each agent's registered tools, preserving specialist
        # scope even when sharing a parent discovery/allowance context.
        offered = list(request.tools) if self.broad else [item for item in request.tools if getattr(item, "name", None) in selected]
        schemas = [convert_to_openai_tool(item) for item in offered]
        self.measurements.append({"names": [item["function"]["name"] for item in schemas],
                                  "schema_bytes": len(json.dumps(schemas, ensure_ascii=False).encode("utf-8"))})
        return request.override(tools=offered)

    def wrap_model_call(self, request, handler):
        self.check_authority()
        return handler(request if self.filtered_by_context else self.prepare_model_request(request))

    def wrap_tool_call(self, request, handler):
        self.check_authority()
        name = request.tool_call["name"]
        if name in self.registered and name not in self.available():
            arguments = request.tool_call.get("args") or {}
            capability = arguments.get("capability_id")
            audit_name = (capability if isinstance(capability, str) and capability in self.ctx.connector_reads
                          else "connector.invoke_read") if name == "invoke_connector_read" else name
            self.ctx.record(audit_name, {"allowed": False, "reason": "Current capability unavailable."})
            denial = {"status": "blocked", "reason": "Current capability unavailable"}
            if name == "discover_connector_reads":
                denial["capabilities"] = []
            return ToolMessage(content=json.dumps(denial), tool_call_id=request.tool_call["id"])
        control = self.ctx.run_control
        payload = {"name": name, "call_id": hashlib.sha256(str(request.tool_call.get("id", "")).encode()).hexdigest()[:16]}
        if control:
            control.emit("tool_started", payload)
        try:
            result = handler(request)
        except BaseException:
            if control:
                control.emit("tool_failed", payload)
            raise
        if control:
            # Completion means the handler returned, not independent verification
            # or approval of a consequential external operation.
            control.emit("tool_completed", payload)
            control.check()
        return result
