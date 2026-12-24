"""Checkpointed, deterministic review of a supplied document against explicit text checks."""

from pydantic import BaseModel, Field

CONTRACT = "document-review.v1"


class DocumentReviewInput(BaseModel):
    plan_id: str = Field(min_length=1, max_length=128)
    document: str = Field(min_length=1, max_length=100_000)
    required_phrases: list[str] = Field(default_factory=list, max_length=20)
    minimum_words: int | None = Field(default=None, ge=1, le=50_000)


def start_review(source_run_id: str, body: DocumentReviewInput) -> dict:
    phrases = [" ".join(phrase.split()) for phrase in body.required_phrases]
    if not body.document.strip() or any(not phrase or len(phrase) > 200 for phrase in phrases):
        raise ValueError("Provide a document and nonempty phrases of at most 200 characters.")
    if not phrases and body.minimum_words is None:
        raise ValueError("Provide at least one explicit document check.")
    checks = [{"kind": "contains", "expected": phrase} for phrase in phrases]
    if body.minimum_words is not None:
        checks.append({"kind": "minimum_words", "expected": body.minimum_words})
    state = {"contract_version": CONTRACT, "source_run_id": source_run_id, "plan_id": body.plan_id,
             "document": body.document, "checks": checks, "results": [], "status": "INTERRUPTED"}
    return advance_review(state, limit=1)


def advance_review(state: dict, *, limit: int = 21) -> dict:
    """Continue at the next unrecorded check; completed checks are never repeated."""
    if state.get("contract_version") != CONTRACT or limit < 1:
        raise ValueError("Invalid document review checkpoint.")
    checks, results = state["checks"], list(state["results"])
    document = " ".join(state["document"].split())
    for check in checks[len(results):len(results) + limit]:
        if check["kind"] == "contains":
            passed = check["expected"].casefold() in document.casefold()
            observed = None
        elif check["kind"] == "minimum_words":
            observed = len(document.split())
            passed = observed >= check["expected"]
        else:
            raise ValueError("Unknown document check.")
        results.append({**check, "passed": passed, "observed": observed})
    complete = len(results) == len(checks)
    return {**state, "results": results, "status": "COMPLETED" if complete else "INTERRUPTED",
            "verdict": ("PASS" if all(item["passed"] for item in results) else "FAIL") if complete else None}


def public_review(state: dict, review_id: str) -> dict:
    return {"id": review_id, **{key: state.get(key) for key in (
        "contract_version", "source_run_id", "plan_id", "status", "verdict", "checks", "results",
    )}}
