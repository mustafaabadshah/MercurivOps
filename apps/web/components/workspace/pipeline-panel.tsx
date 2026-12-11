"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type PipeStage = {
  stage_id: string;
  logical_role: string;
  technology: string;
  execution_environment: string;
  requires_approval: boolean;
  optional: boolean;
};

type PipeDep = {
  edge_id: string;
  source_stage_id: string;
  target_stage_id: string;
  edge_type: string;
};

type PipeArtifact = {
  artifact_id: string;
  artifact_type: string;
  producer_stage_id: string;
  consumer_stage_ids: string[];
};

type PipeRecovery = {
  recovery_id: string;
  trigger_stage_id: string;
  strategy: string;
  reversible: boolean;
  description: string;
};

type PipePrereq = {
  prereq_id: string;
  technology: string;
  description: string;
  availability_state: string;
};

type PipeCandidate = {
  candidate_id: string;
  architecture_candidate_id: string;
  ci_engine: string;
  runner_environment: string;
  deployment_strategy: string;
  eligibility: string;
  stages: PipeStage[];
  dependencies: PipeDep[];
  artifacts: PipeArtifact[];
  recovery_plans: PipeRecovery[];
  prerequisites: PipePrereq[];
  parallel_stage_groups: string[][];
  unknowns: string[];
};

type PipeRejectionSummary = {
  architecture_candidate_id: string;
  ci_engine: string;
  strategy_summary: string;
  violated_constraint: string;
  reason: string;
  count: number;
};

type PipeGenerationResult = {
  generation_id: string;
  requirements_revision: number;
  status: string;
  stale: boolean;
  stale_reasons: string[];
  eligible_candidates: PipeCandidate[];
  conditional_candidates: PipeCandidate[];
  rejected_summaries: PipeRejectionSummary[];
  coverage: {
    architectures_considered: number;
    search_states_expanded: number;
    partial_branches_pruned: number;
    candidates_eligible: number;
    candidates_conditional: number;
    candidates_rejected: number;
    duplicates_removed: number;
    truncated: boolean;
    termination_reason: string;
  };
};

type PipeListResponse = {
  latest: PipeGenerationResult | null;
  generations: PipeGenerationResult[];
};

function PipelineDagSvg({ candidate }: { candidate: PipeCandidate }) {
  const groups = candidate.parallel_stage_groups.length > 0
    ? candidate.parallel_stage_groups
    : [candidate.stages.map(s => s.stage_id)];
  const stageMap = new Map(candidate.stages.map(s => [s.stage_id, s]));
  const maxRows = Math.max(1, ...groups.map(g => g.length));
  const width = Math.max(420, groups.length * 145);
  const height = Math.max(120, maxRows * 68 + 20);
  const pos = new Map<string, { x: number; y: number }>();

  groups.forEach((grp, colIdx) => {
    grp.forEach((sid, rowIdx) => {
      pos.set(sid, { x: 75 + colIdx * 140, y: 40 + rowIdx * 64 });
    });
  });

  return (
    <svg
      role="img"
      aria-label={`Pipeline DAG for ${candidate.ci_engine} ${candidate.deployment_strategy}`}
      viewBox={`0 0 ${width} ${height}`}
      style={{ width: "100%", maxHeight: "220px", border: "1px solid var(--border, #d0d7de)", borderRadius: "6px" }}
    >
      {candidate.dependencies.map(dep => {
        const from = pos.get(dep.source_stage_id);
        const to = pos.get(dep.target_stage_id);
        if (!from || !to) return null;
        return (
          <line
            key={dep.edge_id}
            x1={from.x}
            y1={from.y}
            x2={to.x}
            y2={to.y}
            stroke="currentColor"
            strokeOpacity={dep.edge_type === "governance" ? 0.8 : 0.45}
            strokeDasharray={dep.edge_type === "governance" ? "4 2" : undefined}
            strokeWidth={1.5}
          />
        );
      })}
      {candidate.stages.map(s => {
        const p = pos.get(s.stage_id);
        if (!p) return null;
        return (
          <g key={s.stage_id} transform={`translate(${p.x - 58}, ${p.y - 22})`}>
            <rect
              width={116}
              height={44}
              rx={5}
              fill="var(--surface, #f6f8fa)"
              stroke="currentColor"
              strokeOpacity={s.requires_approval ? 0.85 : 0.35}
            />
            <text x={58} y={19} textAnchor="middle" fontSize={10} fontWeight={600} fill="currentColor">
              {s.logical_role}
            </text>
            <text x={58} y={33} textAnchor="middle" fontSize={9} fill="currentColor" opacity={0.75}>
              {s.technology}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export function PipelinePanel({
  base,
  projectId,
  owner,
}: {
  base: string;
  projectId: string;
  owner: boolean;
}) {
  const [latest, setLatest] = useState<PipeGenerationResult | null>(null);
  const [selectedId, setSelectedId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      setError("");
      const data = await load<PipeListResponse>(
        `${base}/projects/${encodeURIComponent(projectId)}/pipelines`,
        signal,
      );
      if (!signal?.aborted) {
        setLatest(data.latest);
        const first = data.latest?.eligible_candidates[0] ?? data.latest?.conditional_candidates[0];
        if (first) setSelectedId(prev => prev || first.candidate_id);
      }
    } catch (err) {
      if (!signal?.aborted) setError(err instanceof Error ? err.message : "Failed to load pipeline candidates.");
    }
  }, [base, projectId]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function enumerate() {
    setBusy(true);
    setError("");
    try {
      const res = await post<PipeGenerationResult>(
        `${base}/projects/${encodeURIComponent(projectId)}/pipelines/enumerate`,
        {},
      );
      setLatest(res);
      const first = res.eligible_candidates[0] ?? res.conditional_candidates[0];
      setSelectedId(first ? first.candidate_id : "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to enumerate pipeline DAGs.");
    } finally {
      setBusy(false);
    }
  }

  const active = latest ? [...latest.eligible_candidates, ...latest.conditional_candidates] : [];
  const selected = active.find(c => c.candidate_id === selectedId) ?? active[0] ?? null;

  return (
    <section className="card stack" aria-label="Pipeline candidates">
      <div className="data-row">
        <div>
          <h2>Pipeline DAGs</h2>
          {latest ? (
            <small>
              Req rev {latest.requirements_revision} · {latest.status}
              {latest.stale ? " · STALE" : ""}
              {` · ${latest.coverage.candidates_eligible} eligible, ${latest.coverage.candidates_conditional} conditional, ${latest.coverage.candidates_rejected} rejected`}
              {` · ${latest.coverage.search_states_expanded} states expanded`}
            </small>
          ) : (
            <small>Generate architecture candidates first, then enumerate pipeline DAGs.</small>
          )}
        </div>
        {owner && (
          <button type="button" disabled={busy} onClick={() => void enumerate()}>
            {busy ? "Enumerating…" : "Enumerate pipeline DAGs"}
          </button>
        )}
      </div>

      {error && <p role="alert">{error}</p>}

      {latest?.stale && latest.stale_reasons.length > 0 && (
        <p role="status">Stale: {latest.stale_reasons.join(" ")}</p>
      )}

      {active.length > 0 && (
        <div className="stack">
          <div className="row" role="tablist" aria-label="Pipeline candidate selector">
            {active.map(c => (
              <button
                key={c.candidate_id}
                type="button"
                role="tab"
                aria-selected={selected?.candidate_id === c.candidate_id}
                className={selected?.candidate_id === c.candidate_id ? "primary" : "ghost"}
                onClick={() => setSelectedId(c.candidate_id)}
              >
                {c.ci_engine} · {c.deployment_strategy} ({c.eligibility})
              </button>
            ))}
          </div>

          {selected && (
            <div className="stack">
              <PipelineDagSvg candidate={selected} />
              <small>
                CI: {selected.ci_engine} · Runner: {selected.runner_environment} · Parallel groups: {selected.parallel_stage_groups.length}
              </small>
              <details>
                <summary>Stages, artifacts &amp; recovery ({selected.stages.length} stages, {selected.artifacts.length} artifacts)</summary>
                <ul className="stack">
                  {selected.stages.map(s => (
                    <li key={s.stage_id}>
                      <strong>{s.logical_role}</strong> ({s.technology} on {s.execution_environment})
                      {s.requires_approval ? " [Approval required]" : ""}
                      {s.optional ? " [Optional]" : ""}
                    </li>
                  ))}
                  {selected.artifacts.map(a => (
                    <li key={a.artifact_id}>
                      Artifact <strong>{a.artifact_type}</strong>: {a.producer_stage_id} → {a.consumer_stage_ids.join(", ")}
                    </li>
                  ))}
                  {selected.recovery_plans.map(r => (
                    <li key={r.recovery_id}>
                      Recovery ({r.strategy}): {r.description}
                    </li>
                  ))}
                </ul>
              </details>
              {(selected.prerequisites.length > 0 || selected.unknowns.length > 0) && (
                <details>
                  <summary>Prerequisites &amp; unknowns ({selected.prerequisites.length + selected.unknowns.length})</summary>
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
            </div>
          )}
        </div>
      )}

      {latest && latest.rejected_summaries.length > 0 && (
        <details>
          <summary>Rejected pipeline branches ({latest.rejected_summaries.length})</summary>
          <ul className="stack">
            {latest.rejected_summaries.map((r, idx) => (
              <li key={idx}>
                <strong>{r.strategy_summary}</strong> (×{r.count}): {r.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
