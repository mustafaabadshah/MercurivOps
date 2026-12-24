import json

from foundation.agent_runtime.document_handoff import DOCUMENT_HANDOFF_VERSION, parse_document_handoff


def test_document_handoff_preserves_reported_fields():
    report = {"contract_version": DOCUMENT_HANDOFF_VERSION, "findings": ["Include a FAQ"],
              "unknowns": ["Who owns updates?"], "evidence_refs": ["guide-notes"]}
    assert parse_document_handoff(json.dumps(report)) == report
    assert parse_document_handoff(report) == report


def test_document_handoff_rejects_unstructured_and_malformed_results():
    assert parse_document_handoff("A useful prose summary") is None
    assert parse_document_handoff({"contract_version": "other", "findings": ["text"]}) is None
    assert parse_document_handoff({"contract_version": DOCUMENT_HANDOFF_VERSION, "findings": [1]}) is None
    assert parse_document_handoff({"contract_version": DOCUMENT_HANDOFF_VERSION}) is None


def test_document_handoff_bounds_reported_content():
    report = parse_document_handoff({"contract_version": DOCUMENT_HANDOFF_VERSION,
                                     "findings": ["x" * 700] * 20})
    assert report is not None
    assert len(report["findings"]) == 12
    assert all(len(value) <= 500 for value in report["findings"])


def test_document_handoff_extracts_only_matching_task_message():
    from langchain_core.messages import ToolMessage
    from langgraph.types import Command

    from foundation.agent_runtime.discovery import _document_handoff_from_result

    report = {"contract_version": DOCUMENT_HANDOFF_VERSION, "findings": ["Include a FAQ"],
              "unknowns": [], "evidence_refs": ["guide-notes"]}
    result = Command(update={"messages": [
        ToolMessage(content=json.dumps(report), tool_call_id="task-1"),
        ToolMessage(content="Other task", tool_call_id="task-2"),
    ]})
    assert _document_handoff_from_result(result, str(result), "task-1") == report
    assert _document_handoff_from_result(result, str(result), "missing") is None
