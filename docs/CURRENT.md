# Current product and engineering index

Working architecture: **v4.1**, targeted consolidation of v4 with agent-native product principles. P1, P2, and P3 are accepted locally, retaining their PostgreSQL-backed and controlled web/native evidence. **P3.1/P3.2** (Composio Sessions API & autonomous managed harness) are locally verified, and **P3-L** has functional live staging evidence (`5ab1ded`) with production gates open. **P4** evaluation harness (`foundation/agent_runtime/p4_evaluation.py`) is ready with `$0` budget enforcement (`P4_BLOCKED_AUTHORIZATION_OR_BUDGET` pending free-tier key); independent locally testable **P5** governed recovery work (`foundation/v3/mage_worker.py`) proceeds in parallel under the `$0` strategy.

| Authority | Current source |
|---|---|
| Contributor rules | [AGENTS.md](../AGENTS.md) |
| Product intent and target requirements | [PRD](product/PRD.md); distinguish historical lab coverage from commercial qualification |
| Current architecture decision | [ADR-030](architecture/adr/ADR-030-v4-1-agent-native-product-consolidation.md), retaining [ADR-028](architecture/adr/ADR-028-commercial-v4-data-foundation.md) and [ADR-029](architecture/adr/ADR-029-canonical-identity-and-authorization.md) |
| Qualified persistence / identity | [R1.1 gates](architecture/r1.1/06-verification-and-open-gates.md), [R1.2 gates](architecture/r1.2/07-verification-and-open-gates.md) |
| Current implementation slice | [P4 agent intelligence & economics](architecture/p4/00-agent-intelligence-and-economics.md), [P3.2 autonomous managed harness](architecture/p3.1/02-p3-2-autonomous-harness.md), [P3.1 managed integration](architecture/p3.1/01-p3-1-gate-and-evidence.md) & [Composio decision](architecture/p3.1/00-composio-evaluation-and-decision.md), retaining [P3 qualification](architecture/p3/00-implementation-and-gates.md), [P2 qualification](architecture/p2/00-implementation-and-gates.md), [P1 qualification](architecture/p1/00-implementation-and-gates.md) |
| Product diagnosis / migration rationale | [P0 review](architecture/product-reset/00-executive-review.md), not a new implementation mandate |
| Security | [Threat model](security/THREAT_MODEL.md), [current boundaries](architecture/r1.2/05-integration-and-security-matrix.md) and unresolved release gates |
| Active roadmap / checks | [Roadmap](milestones/ROADMAP.md), [verification script](../scripts/verify.ps1) |

Historical M00/M63 designs, internship requirements, proposed infrastructure diagrams and milestone reports remain traceable. They do not establish deployed infrastructure, commercial readiness or permission for future work. Follow the active slice and relevant contracts; do not reread all history or rerun unchanged suites for routine changes. A complete release-candidate acceptance remains required before external release. OpenTelemetry, Prometheus and Grafana remain required platform qualification work.
