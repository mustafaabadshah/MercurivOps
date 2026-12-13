"""Observe model-bound schemas with a scripted model, not a paid-model benchmark."""
import gc
import json
import tempfile
from pathlib import Path

from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.agent_runtime.tool_adapter import ToolRuntimeContext, build_governed_tools
from tests.test_m31_deep_agents import ScriptedToolChatModel

captured = []


class Capture(ScriptedToolChatModel):
    def bind_tools(self, tools, **kwargs):
        captured.append([convert_to_openai_tool(tool) for tool in tools])
        return super().bind_tools(tools, **kwargs)


context = ToolRuntimeContext(workspace_id="p1-metric")
baseline = build_governed_tools(context)
schemas = [convert_to_openai_tool(tool) for tool in baseline.values()]
with tempfile.TemporaryDirectory(prefix="mercurivops-p1-schema-") as temp:
    runtime = MercurivOpsAgentRuntime(checkpoint_db_path=Path(temp) / "graph.sqlite3")
    result = runtime.run_turn(question="Return one answer without tools", thread_id="p1-metric", ctx=context,
                              chat_model=Capture(script=[AIMessage(content="Scripted schema observation")]))
    assert result.answer == "Scripted schema observation" and not result.tool_calls
    observed = next(group for group in captured if set(baseline) <= {tool["function"]["name"] for tool in group})
    output = {
        "classification": "CONTROLLED_SCHEMA_OBSERVATION_NOT_MODEL_QUALITY",
        "application_tools": len(baseline),
        "application_schema_bytes_utf8": len(json.dumps(schemas, ensure_ascii=False).encode()),
        "model_bound_tools": len(observed),
        "model_bound_schema_bytes_utf8": len(json.dumps(observed, ensure_ascii=False).encode()),
        "framework_added_names": sorted({tool["function"]["name"] for tool in observed} - set(baseline)),
        "model_context_prompt_tokens": "NOT_MEASURED",
        "actual_external_model_payload": "NOT_RUN",
        "runtime_events": "Synchronous graph.invoke; buffered tool outcomes marked retrospective. P2 stream()/astream() not implemented.",
        "budget_lifetime": "New TurnBudget per run_turn/resume_turn; durable AgentRun IDs exist, durable economic allowance remains open.",
    }
    gc.collect()
Path("artifacts/p1/p2-baseline.json").write_text(json.dumps(output, indent=2) + "\n")
print(json.dumps(output))
