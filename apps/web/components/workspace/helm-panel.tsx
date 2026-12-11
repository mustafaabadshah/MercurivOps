"use client";

import { type FormEvent, useState } from "react";
import { failureMessage, post } from "../../lib/workspace-api";

type Chart = { name: string; version: string; values: Record<string, unknown>; templates: string[]; source_digest: string };
type ReleasePlan = { release_name: string; namespace: string; chart_name: string; chart_version: string;
  values_revision: string; target_resources: string[]; validation_status: string; unsupported: string[] };

export function HelmPanel({ base, projectId }: { base: string; projectId: string }) {
  const [chart, setChart] = useState<Chart>();
  const [plan, setPlan] = useState<ReleasePlan>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const root = base + "/projects/" + encodeURIComponent(projectId);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const body: Record<string, unknown> = { name: String(form.get("name")), version: String(form.get("version") || "0.1.0") };
      if (form.get("replicas")) body.replicas = Number(form.get("replicas"));
      if (form.get("port")) body.port = Number(form.get("port"));
      if (form.get("image")) body.image = String(form.get("image"));
      setChart(await post<Chart>(root + "/helm/generate", body));
      setPlan(undefined);
    });
  }

  function releasePlan() {
    void run(async () => {
      if (!chart) return;
      setPlan(await post<ReleasePlan>(root + "/helm/release-plan", {
        chart, release_name: "web", namespace: "staging",
      }));
    });
  }

  return <details className="mv-card stack">
    <summary>Helm engineering</summary>
    <form className="row" onSubmit={generate}>
      <label>Chart name <input name="name" required /></label>
      <label>Version <input name="version" defaultValue="0.1.0" /></label>
      <label>Replicas <input name="replicas" type="number" defaultValue="1" /></label>
      <label>Port <input name="port" type="number" /></label>
      <label>Image <input name="image" placeholder="registry/org/app:tag" /></label>
      <button disabled={busy}>Generate chart</button>
    </form>
    {chart && <dl>
      <dt>Chart</dt><dd>{chart.name} · {chart.version}</dd>
      <dt>Templates</dt><dd>{chart.templates.join(", ")}</dd>
      <dt>Values</dt><dd><code>{JSON.stringify(chart.values)}</code></dd>
      <dt>Digest</dt><dd><code>{chart.source_digest.slice(0, 16)}</code></dd>
    </dl>}
    {chart && <button disabled={busy} onClick={releasePlan}>Prepare release plan</button>}
    {plan && <dl>
      <dt>Release</dt><dd>{plan.release_name} · {plan.namespace}</dd>
      <dt>Validation</dt><dd>{plan.validation_status.toLowerCase().replaceAll("_", " ")}</dd>
      <dt>Unsupported</dt><dd>{plan.unsupported.join(", ") || "none"}</dd>
    </dl>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
