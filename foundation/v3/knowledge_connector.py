from dataclasses import dataclass

from pydantic import Field

from foundation.v3.connector_contract import (
    ConnectorDefinition,
    ConnectorRegistry,
    Contract,
    OperationContract,
    RegisteredOperation,
)
from foundation.v3.continuous_knowledge import search_technology_knowledge
from foundation.v3.tech_knowledge import TechnologyKnowledgeStore

CONNECTOR_ID = "knowledge"
VERSION = "1.0.0"
CAPABILITY_ID = "knowledge.evidence.search"


class SearchInput(Contract):
    query: str = Field(min_length=2, max_length=160)
    limit: int = Field(default=5, ge=1, le=10)


class EvidenceMatch(Contract):
    technology: str
    evidence_id: str
    source_url: str
    source_version: str | None
    freshness_status: str
    knowledge_state: str
    retrieval_method: str
    score: int
    reasons: tuple[str, ...]
    excerpt: str


class SearchResult(Contract):
    matches: tuple[EvidenceMatch, ...]


@dataclass(frozen=True)
class AuthorizedKnowledge:
    workspace_id: str
    store: TechnologyKnowledgeStore


def search(arguments: SearchInput, context: AuthorizedKnowledge) -> SearchResult:
    matches = search_technology_knowledge(
        context.store, arguments.query, workspace_id=context.workspace_id, limit=arguments.limit,
    )
    return SearchResult(matches=tuple(
        EvidenceMatch(**{**item, "reasons": tuple(item["reasons"])}) for item in matches
    ))


def register_knowledge(registry: ConnectorRegistry) -> None:
    definition = ConnectorDefinition(
        connector_id=CONNECTOR_ID, version=VERSION, name="Technology knowledge", technology="knowledge",
        category="research", provider="mercurivops", mechanism="internal_service",
        description="Search stored workspace and shared technology evidence.",
        environments=("control_plane",), authentication_methods=("workspace_session",),
        minimum_compatibility="MercurivOps M40.2", maturity="T4", trust="first_party",
    )
    contract = OperationContract(
        capability_id=CAPABILITY_ID, connector_id=CONNECTOR_ID, name="Search stored evidence",
        environment="control_plane", required_permissions=("workspace:read",),
        risk="R0", max_autonomy="L0", mutates_state=False, supports_dry_run=False, approval="none",
        idempotency="read_only", timeout_seconds=15, max_response_bytes=24_000,
        verification="persisted_evidence_ids_and_freshness", maturity="T4",
    )
    registry.register(definition, (RegisteredOperation(contract, SearchInput, SearchResult, search),))
