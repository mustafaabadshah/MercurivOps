"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type ArtifactValidation = {
  validator_id: string;
  scope: string;
  status: string;
  diagnostics: string[];
};

type ArtifactDiff = {
  target_path: string;
  expected_base_sha256: string | null;
  proposed_sha256: string;
  unified_diff: string;
};

type ArtifactRec = {
  artifact_id: string;
  target_path: string;
  artifact_format: string;
  technology: string;
  action: string;
  expected_base_sha256: string | null;
  proposed_sha256: string;
  content: string;
  diff: ArtifactDiff | null;
  validations: ArtifactValidation[];
  maturity: string;
};

type PlaceholderRec = {
  key: string;
  category: string;
  description: string;
  required: boolean;
  sensitive: boolean;
};

type NativeVal = {
  tool: string;
  status: string;
  note: string;
};

type BundleResult = {
  bundle_id: string;
  requirements_revision: number;
  status: string;
  overall_maturity: string;
  stale: boolean;
  stale_reasons: string[];
  artifacts: ArtifactRec[];
  placeholders: PlaceholderRec[];
  native_validators: NativeVal[];
};

type BundleListResponse = {
  latest: BundleResult | null;
  bundles: BundleResult[];
};

export function ArtifactPanel({
  base,
  projectId,
  owner,
}: {
  base: string;
  projectId: string;
  owner: boolean;
}) {
  const [latest, setLatest] = useState<BundleResult | null>(null);
  const [selectedPath, setSelectedPath] = useState("");
  const [showDiff, setShowDiff] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async (signal?: AbortSignal) => {
    try {
      setError("");
      const data = await load<BundleListResponse>(
        `${base}/projects/${encodeURIComponent(projectId)}/artifacts`,
        signal,
      );
      if (!signal?.aborted && data.latest) {
        setLatest(data.latest);
        const first = data.latest.artifacts[0];
        if (first) setSelectedPath(prev => prev || first.target_path);
      }
    } catch (err) {
      if (!signal?.aborted) setError(err instanceof Error ? err.message : "Failed to load artifact bundle.");
    }
  }, [base, projectId]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh(controller.signal);
    return () => controller.abort();
  }, [refresh]);

  async function compile() {
    setBusy(true);
    setError("");
    try {
      const res = await post<BundleResult>(
        `${base}/projects/${encodeURIComponent(projectId)}/artifacts/compile`,
        {},
      );
      setLatest(res);
      setSelectedPath(res.artifacts[0]?.target_path ?? "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to compile engineering artifacts.");
    } finally {
      setBusy(false);
    }
  }

  const selected = latest?.artifacts.find(a => a.target_path === selectedPath) ?? latest?.artifacts[0] ?? null;

  return (
    <section className="card stack" aria-label="Compiled artifacts">
      <div className="data-row">
        <div>
          <h2>Compiled artifacts</h2>
          {latest ? (
            <small>
              Req rev {latest.requirements_revision} · {latest.status} · {latest.overall_maturity}
              {latest.stale ? " · STALE" : ""}
              {` · ${latest.artifacts.length} file(s)`}
            </small>
          ) : (
            <small>Evaluate candidates first, then compile concrete configuration artifacts.</small>
          )}
        </div>
        <div className="row">
          {latest && !latest.stale && (
            <a
              className="ghost"
              href={`/api${base}/projects/${encodeURIComponent(projectId)}/artifacts/${encodeURIComponent(latest.bundle_id)}/export`}
            >
              Export bundle
            </a>
          )}
          {owner && (
            <button type="button" disabled={busy} onClick={() => void compile()}>
              {busy ? "Compiling…" : "Compile artifacts"}
            </button>
          )}
        </div>
      </div>

      {error && <p role="alert">{error}</p>}

      {latest?.stale && latest.stale_reasons.length > 0 && (
        <p role="status">Stale: {latest.stale_reasons.join(" ")}</p>
      )}

      {latest && latest.artifacts.length > 0 && (
        <div className="stack">
          <div className="row" role="tablist" aria-label="Artifact file selector">
            {latest.artifacts.map(a => (
              <button
                key={a.artifact_id}
                type="button"
                role="tab"
                aria-selected={selected?.target_path === a.target_path}
                className={selected?.target_path === a.target_path ? "primary" : "ghost"}
                onClick={() => setSelectedPath(a.target_path)}
              >
                {a.target_path} ({a.action})
              </button>
            ))}
          </div>

          {selected && (
            <div className="stack">
              <div className="data-row">
                <small>
                  {selected.action} · {selected.maturity} · SHA-256: <code>{selected.proposed_sha256.slice(0, 12)}</code>
                </small>
                {selected.diff && (
                  <button type="button" className="ghost" onClick={() => setShowDiff(v => !v)}>
                    {showDiff ? "View content" : "View diff"}
                  </button>
                )}
              </div>
              <pre style={{ overflowX: "auto", padding: "8px", borderRadius: "6px", background: "var(--surface, #f6f8fa)", fontSize: "12px" }}>
                <code>{showDiff && selected.diff ? selected.diff.unified_diff : selected.content}</code>
              </pre>
              <details>
                <summary>Validation &amp; placeholders ({selected.validations.length} checks, {latest.placeholders.length} placeholders)</summary>
                <ul className="stack">
                  {selected.validations.map((v, idx) => (
                    <li key={idx}>
                      <strong>{v.status}</strong> ({v.scope}): {v.validator_id}
                      {v.diagnostics.length > 0 ? ` — ${v.diagnostics.join("; ")}` : ""}
                    </li>
                  ))}
                  {latest.placeholders.map(p => (
                    <li key={p.key}>
                      Placeholder <code>{p.key}</code> ({p.category}): {p.description}
                    </li>
                  ))}
                  {latest.native_validators.map(nv => (
                    <li key={nv.tool}>
                      Native {nv.tool}: <strong>{nv.status}</strong>
                    </li>
                  ))}
                </ul>
              </details>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
