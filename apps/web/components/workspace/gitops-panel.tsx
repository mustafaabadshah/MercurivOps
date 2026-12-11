"use client";

import { type FormEvent, useState } from "react";
import { failureMessage, post } from "../../lib/workspace-api";

type Drift = { application: Record<string, unknown>; classification: string; drift_fields: string[]; evidence: string[] };

export function GitOpsPanel({ base, projectId }: { base: string; projectId: string }) {
  const [drift, setDrift] = useState<Drift>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const root = base + "/projects/" + encodeURIComponent(projectId);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function compare(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const desired = JSON.parse(String(form.get("desired") || "{}")) as Record<string, unknown>;
      const live = JSON.parse(String(form.get("live") || "{}")) as Record<string, unknown>;
      const application = {
        repository: String(form.get("repository")), base_commit: String(form.get("base_commit")),
        manifest_path: String(form.get("manifest_path")), target_cluster: String(form.get("target_cluster")),
        namespace: String(form.get("namespace")), resource_kind: "Deployment",
        resource_name: String(form.get("resource_name")),
        desired_sha256: String(form.get("desired_sha256")),
      };
      setDrift(await post<Drift>(root + "/gitops/drift", { application, desired, live }));
    });
  }

  return <details className="mv-card stack">
    <summary>GitOps drift intelligence</summary>
    <form className="stack" onSubmit={compare}>
      <div className="row">
        <label>Repository <input name="repository" required /></label>
        <label>Base commit <input name="base_commit" required /></label>
      </div>
      <label>Manifest path <input name="manifest_path" required /></label>
      <div className="row">
        <label>Cluster <input name="target_cluster" required /></label>
        <label>Namespace <input name="namespace" required /></label>
        <label>Resource <input name="resource_name" required /></label>
      </div>
      <label>Desired SHA-256 <input name="desired_sha256" required /></label>
      <label>Desired manifest JSON <textarea name="desired" rows={4} /></label>
      <label>Live manifest JSON <textarea name="live" rows={4} /></label>
      <button disabled={busy}>Compare desired vs live</button>
    </form>
    {drift && <dl>
      <dt>Classification</dt><dd>{drift.classification.toLowerCase().replaceAll("_", " ")}</dd>
      {drift.drift_fields.length > 0 && <><dt>Drift fields</dt><dd>{drift.drift_fields.join(", ")}</dd></>}
      {drift.evidence.length > 0 && <><dt>Evidence</dt><dd>{drift.evidence.join(" · ")}</dd></>}
    </dl>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
