"use client";

import { useState } from "react";
import { failureMessage, post } from "../../lib/workspace-api";

/** Prepare the chart files as changes to approve. Nothing is deployed. */
export function HelmChart({ base, project, conversation, onProposed }: {
  base: string; project: string; conversation: string; onProposed: () => void;
}) {
  const [working, setWorking] = useState(false);
  const [detail, setDetail] = useState("");
  const [error, setError] = useState("");
  async function prepare() {
    setWorking(true); setError("");
    try {
      const done = await post<{ detail: string }>(`${base}/projects/${encodeURIComponent(project)}/helm/proposal`,
        { conversation_id: conversation });
      setDetail(done.detail);
      onProposed();
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setWorking(false); }
  }
  return <div className="stack" data-testid="helm-chart">
    {detail && <p role="status">{detail}</p>}
    {error && <div className="error" role="alert">{error}</div>}
    {!conversation && <p className="banner warn">Ask one question in this chat first, so the change has a place to appear.</p>}
    <div className="row"><button type="button" className="primary" disabled={working || !conversation}
      onClick={() => void prepare()}>{working ? "Preparing…" : "Prepare the Helm chart"}</button></div>
  </div>;
}
