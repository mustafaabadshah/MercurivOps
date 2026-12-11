"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type CriterionMeasurement = {
  criterion_id: string;
  label: string;
  observed_summary: string;
  lower_bound: number | null;
  upper_bound: number | null;
  evidence_status: string;
};

type ConstraintTrace = {
  requirement_id: string;
  key: string;
  final_decision: string;
  explanation: string;
};

type ScoreInterval = {
  lower_score: number;
  upper_score: number;
  evidence_coverage_ratio: number;
  uncertain_criteria: string[];
};

type CandidateEval = {
  candidate_id: string;
  title: string;
  technical_compatibility: string;
  operational_availability: string;
  ranking_group: string;
  pareto_status: string;
  dominance_explanation: string;
  tradeoff_summary: string;
  score_interval: ScoreInterval | null;
  criteria: CriterionMeasurement[];
  constraint_trace: ConstraintTrace[];
  prerequisites: string[];
  unknowns: string[];
};

type EvalResult = {
  evaluation_id: string;
  requirements_revision: number;
  status: string;
  stale: boolean;
  stale_reasons: string[];
  preference_profile: { name: string };
  evaluations: CandidateEval[];
  eligible_ranked: string[];
  conditional_opportunities: string[];
  rejected_excluded: string[];
  pareto: { frontier_candidate_ids: string[] };
  sensitivity: { robust: boolean; baseline_profile: string };
};

type EvalListResponse = {
  latest: EvalResult | null;
  evaluations: EvalResult[];
};

const PROFILE_OPTIONS = [
  { id: "balanced", label: "Balanced" },
  { id: "minimize_cost", label: "Minimize cost" },
  { id: "security_first", label: "Security first" },
  { id: "preserve_infrastructure", label: "Preserve infrastructure" },
  { id: "minimize_complexity", label: "Minimize complexity" },
];

export function EvaluationPanel({
  base,
  projectId,
  owner,
}: {
  base: string;
  projectId: string;
  owner: boolean;
}) {
  const [latest, setLatest] = useState<EvalResult | null>(null);
  const [profileName, setProfileName] = useState("balanced");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      setError("");
      const data = await load<EvalListResponse>(
        `${base}/projects/${encodeURIComponent(projectId)}/evaluations`,
        signal,
      );
      if (!signal?.aborted && data.latest) {
        setLatest(data.latest);
        setProfileName(data.latest.preference_profile.name);
      }
    } catch (err) {
      if (!signal?.aborted) setError(err instanceof Error ? err.message : "Failed to load compatibility evaluation.");
    }
  }, [base, projectId]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function runEval() {
    setBusy(true);
    setError("");
    try {
      const res = await post<EvalResult>(
        `${base}/projects/${encodeURIComponent(projectId)}/evaluations/run`,
        { preference_profile_name: profileName },
      );
      setLatest(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to run compatibility evaluation.");
    } finally {
      setBusy(false);
    }
  }

  async function changeProfile(nextName: string) {
    setProfileName(nextName);
    if (!latest || latest.stale) return;
    setBusy(true);
    setError("");
    try {
      const updated = await post<EvalResult>(
        `${base}/projects/${encodeURIComponent(projectId)}/evaluations/${encodeURIComponent(latest.evaluation_id)}/rerank`,
        { preference_profile_name: nextName },
      );
      setLatest(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to re-rank candidates.");
    } finally {
      setBusy(false);
    }
  }

  const byId = new Map((latest?.evaluations ?? []).map(e => [e.candidate_id, e]));
  const rankedItems = [...(latest?.eligible_ranked ?? []), ...(latest?.conditional_opportunities ?? [])]
    .map(id => byId.get(id))
    .filter((item): item is CandidateEval => Boolean(item));
  const rejectedItems = (latest?.rejected_excluded ?? [])
    .map(id => byId.get(id))
    .filter((item): item is CandidateEval => Boolean(item));

  return (
    <section className="card stack" aria-label="Compatibility & ranking">
      <div className="data-row">
        <div>
          <h2>Compatibility &amp; ranking</h2>
          {latest ? (
            <small>
              Req rev {latest.requirements_revision} · {latest.status}
              {latest.stale ? " · STALE" : ""}
              {` · Profile: ${latest.preference_profile.name}`}
              {` · Pareto frontier: ${latest.pareto.frontier_candidate_ids.length}`}
              {` · Sensitivity: ${latest.sensitivity.robust ? "robust" : "priority-sensitive"}`}
            </small>
          ) : (
            <small>Generate architecture and pipeline candidates, then run compatibility evaluation.</small>
          )}
        </div>
        {owner && (
          <div className="row">
            <label>
              Preference profile
              <select
                aria-label="Preference profile"
                disabled={busy}
                value={profileName}
                onChange={e => void changeProfile(e.target.value)}
              >
                {PROFILE_OPTIONS.map(opt => (
                  <option key={opt.id} value={opt.id}>{opt.label}</option>
                ))}
              </select>
            </label>
            <button type="button" disabled={busy} onClick={() => void runEval()}>
              {busy ? "Evaluating…" : "Evaluate & rank candidates"}
            </button>
          </div>
        )}
      </div>

      {error && <p role="alert">{error}</p>}

      {latest?.stale && latest.stale_reasons.length > 0 && (
        <p role="status">Stale: {latest.stale_reasons.join(" ")}</p>
      )}

      {rankedItems.length > 0 && (
        <ol className="stack">
          {rankedItems.map(ev => (
            <li key={ev.candidate_id} className="stack">
              <div>
                <strong>{ev.title}</strong> · {ev.technical_compatibility} · {ev.operational_availability} · {ev.pareto_status}
                {ev.score_interval && (
                  <span> · Score interval: [{ev.score_interval.lower_score}–{ev.score_interval.upper_score}]</span>
                )}
              </div>
              <small>{ev.tradeoff_summary} {ev.dominance_explanation}</small>
              <details>
                <summary>Constraint trace, criteria &amp; prerequisites ({ev.constraint_trace.length} constraints)</summary>
                <ul className="stack">
                  {ev.constraint_trace.map(t => (
                    <li key={t.requirement_id}>
                      <strong>{t.final_decision}</strong> ({t.key}): {t.explanation}
                    </li>
                  ))}
                  {ev.criteria.map(c => (
                    <li key={c.criterion_id}>
                      <strong>{c.label}</strong> [{c.evidence_status}]: {c.observed_summary}
                    </li>
                  ))}
                  {ev.prerequisites.map((p, idx) => (
                    <li key={idx}>Prerequisite: {p}</li>
                  ))}
                </ul>
              </details>
            </li>
          ))}
        </ol>
      )}

      {rejectedItems.length > 0 && (
        <details>
          <summary>Rejected options ({rejectedItems.length})</summary>
          <ul className="stack">
            {rejectedItems.map(r => (
              <li key={r.candidate_id}>
                <strong>{r.title}</strong> ({r.technical_compatibility}): {r.tradeoff_summary}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
