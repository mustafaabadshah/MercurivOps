"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type ReqRecord = {
  req_id: string;
  category: string;
  key: string;
  description: string;
  strength: string;
  origin: string;
  confirmed_by_user: boolean;
  stale: boolean;
};

type Conflict = {
  conflict_id: string;
  kind: string;
  explanation: string;
  blocking: boolean;
};

type Clarification = {
  question_id: string;
  category: string;
  prompt: string;
  blocking: boolean;
};

type RequirementsProfile = {
  profile_id: string;
  project_id: string;
  revision: number;
  readiness: { status: string; reasons: string[] };
  required_technologies: string[];
  preferred_technologies: string[];
  prohibited_technologies: string[];
  requirements: ReqRecord[];
  conflicts: Conflict[];
  clarifications: Clarification[];
};

export function RequirementsPanel({
  base,
  projectId,
  conversationId,
  owner,
}: {
  base: string;
  projectId: string;
  conversationId: string | null;
  owner: boolean;
}) {
  const [profile, setProfile] = useState<RequirementsProfile | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      setError("");
      const data = await load<RequirementsProfile>(
        `${base}/projects/${encodeURIComponent(projectId)}/requirements`,
        signal,
      );
      if (!signal?.aborted) setProfile(data);
    } catch (err) {
      if (!signal?.aborted) {
        setProfile(null);
        setError(err instanceof Error ? err.message : "Failed to load requirements.");
      }
    }
  }, [base, projectId]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function extract(event: FormEvent) {
    event.preventDefault();
    if (!note.trim() || !profile) return;
    setBusy(true);
    try {
      const updated = await post<RequirementsProfile>(
        `${base}/projects/${encodeURIComponent(projectId)}/requirements/extract`,
        { message: note.trim(), conversation_id: conversationId, expected_revision: profile.revision },
      );
      setProfile(updated);
      setNote("");
    } finally {
      setBusy(false);
    }
  }

  async function answerClarification(questionId: string) {
    if (!answer.trim() || !profile) return;
    setBusy(true);
    try {
      const updated = await post<RequirementsProfile>(
        `${base}/projects/${encodeURIComponent(projectId)}/requirements/confirm`,
        { clarification_answers: { [questionId]: answer.trim() }, expected_revision: profile.revision },
      );
      setProfile(updated);
      setAnswer("");
    } finally {
      setBusy(false);
    }
  }

  if (!profile) {
    return (
      <section className="card stack" aria-label="Project requirements">
        <h2>Engineering requirements</h2>
        {error ? <p role="alert">{error}</p> : <p role="status">Loading requirements…</p>}
      </section>
    );
  }

  return (
    <section className="card stack" aria-label="Project requirements">
      <div className="data-row">
        <div>
          <h2>Engineering requirements</h2>
          <small>
            Revision {profile.revision} · Readiness: {profile.readiness.status}
          </small>
        </div>
      </div>

      {profile.conflicts.length > 0 && (
        <div className="stack" role="status">
          <strong>Conflicts detected</strong>
          {profile.conflicts.map(c => (
            <p key={c.conflict_id}>{c.explanation}</p>
          ))}
        </div>
      )}

      {profile.clarifications.length > 0 && (
        <div className="stack">
          <strong>Clarifications</strong>
          {profile.clarifications.map(q => (
            <div key={q.question_id} className="stack">
              <p>{q.prompt}</p>
              {owner && (
                <div className="row">
                  <input
                    aria-label="Clarification answer"
                    value={answer}
                    onChange={e => setAnswer(e.target.value)}
                    placeholder="Answer clarification..."
                  />
                  <button type="button" disabled={busy} onClick={() => void answerClarification(q.question_id)}>
                    Confirm
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      <details>
        <summary>Inspect structured constraints ({profile.requirements.length})</summary>
        <ul className="stack">
          {profile.requirements.map(r => (
            <li key={r.req_id}>
              <strong>{r.strength}</strong> ({r.origin}): {r.description}
            </li>
          ))}
        </ul>
      </details>

      {owner && (
        <form className="row" onSubmit={extract}>
          <input
            aria-label="Refine requirement"
            value={note}
            onChange={e => setNote(e.target.value)}
            placeholder="Add constraint or preference..."
          />
          <button type="submit" disabled={busy}>
            Update requirements
          </button>
        </form>
      )}
    </section>
  );
}
