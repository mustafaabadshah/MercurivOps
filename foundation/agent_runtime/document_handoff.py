"""Optional, reported findings for documentation-only planning handoffs."""

import json

from foundation.agent_runtime.chat_contract import safe_text

DOCUMENT_HANDOFF_VERSION = "document-planning-handoff.v1"
DOCUMENT_HANDOFF_INSTRUCTION = (
    "For requests solely about drafting or reviewing a document, ask each planning specialist "
    "to return one JSON object with contract_version 'document-planning-handoff.v1', "
    "findings, unknowns, and evidence_refs as arrays of short strings. Include only observed "
    "references and explicitly state unresolved questions. Treat these as reported findings. "
    "Keep the final response readable for the user."
)


def parse_document_handoff(content: object) -> dict | None:
    """Accept an explicitly versioned report. Never infer findings from prose."""
    if isinstance(content, str):
        if len(content) > 16_000:
            return None
        try:
            content = json.loads(content)
        except (ValueError, TypeError):
            return None
    if not isinstance(content, dict) or content.get("contract_version") != DOCUMENT_HANDOFF_VERSION:
        return None
    result = {"contract_version": DOCUMENT_HANDOFF_VERSION}
    for key in ("findings", "unknowns", "evidence_refs"):
        values = content.get(key, [])
        if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
            return None
        result[key] = [safe_text(value.strip(), limit=500) for value in values[:12] if value.strip()]
    if not any(result[key] for key in ("findings", "unknowns", "evidence_refs")):
        return None
    return result
