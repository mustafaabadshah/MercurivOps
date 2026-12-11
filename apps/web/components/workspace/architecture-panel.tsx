"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type ArchComponent = {
  component_id: string;
  logical_role: string;
  technology: string;
  deployment_environment: string;
  status: string;
};

type ArchRelationship = {
  rel_id: string;
  source_id: string;
  target_id: string;
  relationship_type: string;
  description: string;
};

type ArchConstraintResult = {
  requirement_id: string;
  status: string;
  explanation: string;
};

type ArchPrerequisite = {
  prereq_id: string;
  technology: string;
  description: string;
  availability_state: string;
};

type ArchEvidence = {
  evidence_id: string;
  kind: string;
  ref: string;
  summary: string;
};

type ArchCandidate = {
  candidate_id: string;
  family: string;
  title: string;
  summary: string;
  deployment_topology: string;
  eligibility: string;
  preserved_resources: string[];
  required_changes: string[];
  unknowns: string[];
  rejection_reasons: string[];
  components: ArchComponent[];
  relationships: ArchRelationship[];
  constraint_evaluations: ArchConstraintResult[];
  prerequisites: ArchPrerequisite[];
  evidence: ArchEvidence[];
};

type ArchGenerationResult = {
  generation_id: string;
  requirements_revision: number;
  status: string;
  stale: boolean;
  stale_reasons: string[];
  eligible_candidates: ArchCandidate[];
  conditional_candidates: ArchCandidate[];
  rejected_candidates: ArchCandidate[];
  coverage: {
    patterns_considered: number;
    candidates_eligible: number;
    candidates_conditional: number;
    candidates_rejected: number;
  };
};

type ArchListResponse = {
  latest: ArchGenerationResult | null;
  generations: ArchGenerationResult[];
};

function TopologyDiagram({ candidate }: { candidate: ArchCandidate }) {
  const cols = Math.max(1, candidate.components.length);
  const width = Math.max(360, cols * 160);
  const pos = new Map<string, { x: number; y: number }>();
  candidate.components.forEach((c, idx) => {
    pos.set(c.component_id, { x: 80 + idx * 160, y: 64 });
  });

  return (
    <div className="stack">
      <svg
        role="img"
        aria-label={`Topology diagram for ${candidate.title}`}
        viewBox={`0 0 ${width} 128`}
        style={{ width: "100%", maxHeight: "140px", border: "1px solid var(--border, #d0d7de)", borderRadius: "6px" }}
      >
        {candidate.relationships.map(rel => {
          const from = pos.get(rel.source_id);
          const to = pos.get(rel.target_id);
          if (!from || !to) return null;
          return (
            <line
              key={rel.rel_id}
              x1={from.x}
              y1={from.y}
              x2={to.x}
              y2={to.y}
              stroke="currentColor"
              strokeOpacity={0.45}
              strokeWidth={1.5}
            />
          );
        })}
        {candidate.components.map(c => {
          const p = pos.get(c.component_id)!;
          return (
            <g key={c.component_id} transform={`translate(${p.x - 64}, ${p.y - 26})`}>
              <rect
                width={128}
                height={52}
                rx={6}
                fill="var(--surface, #f6f8fa)"
                stroke="currentColor"
                strokeOpacity={0.35}
              />
              <text x={64} y={22} textAnchor="middle" fontSize={11} fontWeight={600} fill="currentColor">
                {c.technology}
              </text>
              <text x={64} y={38} textAnchor="middle" fontSize={10} fill="currentColor" opacity={0.75}>
                {c.status} · {c.logical_role}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

export function ArchitecturePanel({
  base,
  projectId,
  owner,
}: {
  base: string;
  projectId: string;
  owner: boolean;
}) {
  const [latest, setLatest] = useState<ArchGenerationResult | null>(null);
  const [selectedId, setSelectedId] = useState<string>("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      setError("");
      const data = await load<ArchListResponse>(
        `${base}/projects/${encodeURIComponent(projectId)}/architectures`,
        signal,
      );
      if (!signal?.aborted) {
        setLatest(data.latest);
        const first = data.latest?.eligible_candidates[0] ?? data.latest?.conditional_candidates[0];
        if (first) setSelectedId(prev => prev || first.candidate_id);
      }
    } catch (err) {
      if (!signal?.aborted) setError(err instanceof Error ? err.message : "Failed to load architecture candidates.");
    }
  }, [base, projectId]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function generate() {
    setBusy(true);
    setError("");
    try {
      const res = await post<ArchGenerationResult>(
        `${base}/projects/${encodeURIComponent(projectId)}/architectures/generate`,
        {},
      );
      setLatest(res);
      const first = res.eligible_candidates[0] ?? res.conditional_candidates[0];
      setSelectedId(first ? first.candidate_id : "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to generate architecture candidates.");
    } finally {
      setBusy(false);
    }
  }

  const activeCandidates = latest ? [...latest.eligible_candidates, ...latest.conditional_candidates] : [];
  const selected = activeCandidates.find(c => c.candidate_id === selectedId) ?? activeCandidates[0] ?? null;

  return (
    <section className="card stack" aria-label="Architecture candidates">
      <div className="data-row">
        <div>
          <h2>Architecture candidates</h2>
          {latest ? (
            <small>
              Req rev {latest.requirements_revision} · {latest.status}
              {latest.stale ? " · STALE" : ""}
              {` · ${latest.coverage.candidates_eligible} eligible, ${latest.coverage.candidates_conditional} conditional, ${latest.coverage.candidates_rejected} rejected`}
            </small>
          ) : (
            <small>No architecture candidates generated yet.</small>
          )}
        </div>
        {owner && (
          <button type="button" disabled={busy} onClick={() => void generate()}>
            {busy ? "Generating…" : "Generate architecture candidates"}
          </button>
        )}
      </div>

      {error && <p role="alert">{error}</p>}

      {latest?.stale && latest.stale_reasons.length > 0 && (
        <p role="status">Stale: {latest.stale_reasons.join(" ")}</p>
      )}

      {activeCandidates.length > 0 && (
        <div className="stack">
          <div className="row" role="tablist" aria-label="Candidate selector">
            {activeCandidates.map(c => (
              <button
                key={c.candidate_id}
                type="button"
                role="tab"
                aria-selected={selected?.candidate_id === c.candidate_id}
                className={selected?.candidate_id === c.candidate_id ? "primary" : "ghost"}
                onClick={() => setSelectedId(c.candidate_id)}
              >
                {c.title} ({c.eligibility})
              </button>
            ))}
          </div>

          {selected && (
            <div className="stack">
              <p>{selected.summary}</p>
              <TopologyDiagram candidate={selected} />
              <small>
                Topology: {selected.deployment_topology}
                {selected.preserved_resources.length > 0
                  ? ` · Preserved: ${selected.preserved_resources.join(", ")}`
                  : ""}
              </small>
              {selected.unknowns.length > 0 && (
                <details>
                  <summary>Prerequisites &amp; unknowns ({selected.unknowns.length + selected.prerequisites.length})</summary>
                  <ul className="stack">
                    {selected.prerequisites.map(p => (
                      <li key={p.prereq_id}>
                        <strong>{p.availability_state}</strong>: {p.description}
                      </li>
                    ))}
                    {selected.unknowns.map((u, idx) => (
                      <li key={idx}>{u}</li>
                    ))}
                  </ul>
                </details>
              )}
              <details>
                <summary>Constraints &amp; evidence ({selected.constraint_evaluations.length})</summary>
                <ul className="stack">
                  {selected.constraint_evaluations.map(ev => (
                    <li key={ev.requirement_id}>
                      <strong>{ev.status}</strong>: {ev.explanation}
                    </li>
                  ))}
                  {selected.evidence.map(e => (
                    <li key={e.evidence_id}>
                      <strong>{e.kind}</strong> ({e.ref}): {e.summary}
                    </li>
                  ))}
                </ul>
              </details>
            </div>
          )}
        </div>
      )}

      {latest && latest.rejected_candidates.length > 0 && (
        <details>
          <summary>Rejected architectures ({latest.rejected_candidates.length})</summary>
          <ul className="stack">
            {latest.rejected_candidates.map(r => (
              <li key={r.candidate_id}>
                <strong>{r.title}</strong>: {r.rejection_reasons.join("; ")}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
