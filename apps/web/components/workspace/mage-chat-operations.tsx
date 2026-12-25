"use client";

import { type FormEvent, useEffect, useState } from "react";
import { failureMessage } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";
import { ApprovalMarker } from "./approval-review";

type Proposal = { proposal_id: string; status: string; pipeline_uuid: string; schedule_id: string; digest: string };
type Receipt = {
  operation_id: string;
  pipeline_uuid: string;
  state: string;
  provider_run_id: string | null;
  verified: boolean;
  unreconciled: boolean;
};

export function MageChatOperations({ base, projectId, owner, messageCount }: {
  base: string; projectId: string; owner: boolean; messageCount: number;
}) {
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [operations, setOperations] = useState<Receipt[]>([]);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [nonce, setNonce] = useState(0);
  const root = base + "/projects/" + encodeURIComponent(projectId) + "/mage";

  useEffect(() => {
    let active = true;
    void (async () => {
      try {
        const p = await webClient.get<{ proposals: Proposal[] }>(root + "/proposals");
        const e = await webClient.get<{ operations: Receipt[] }>(root + "/executions");
        if (active) { setProposals(p.proposals); setOperations(e.operations); setError(""); }
      } catch (failure) {
        if (active) setError(failureMessage(failure));
      }
    })();
    return () => { active = false; };
  }, [root, nonce, messageCount]);

  const latest = proposals.find(item => item.status === "PROPOSED" || item.status === "APPROVED");

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await action(); setNonce(value => value + 1); }
    catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  function enqueue(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!latest) return;
    void act(async () => {
      await webClient.post(root + "/executions/" + latest.proposal_id + "/enqueue", {
        operation_id: "op-" + Date.now().toString(36),
        trigger_token: token,
      });
      setToken("");
      setNotice("Enqueued for the governed worker.");
    });
  }

  // Conversations that never touched Mage should not carry an empty panel.
  if (!latest && !operations.length && !error && !notice) return null;

  return <details className="mv-card stack" data-testid="mage-chat-ops">
    <summary>Mage operation</summary>
    {latest ? <div className="stack">
      <p>Reviewed proposal {latest.proposal_id} · pipeline {latest.pipeline_uuid} · schedule {latest.schedule_id}</p>
      {owner && latest.status === "PROPOSED" && <div className="row">
        <ApprovalMarker id={latest.proposal_id} title={`Mage pipeline ${latest.pipeline_uuid}`} />
        <button disabled={busy} onClick={() => void act(async () => {
          await webClient.post(root + "/executions/" + latest.proposal_id + "/approve");
          setNotice("Owner approval recorded.");
        })}>Approve</button>
      </div>}
      {owner && <form className="row" onSubmit={enqueue}>
        <label>Mage trigger token <input type="password" autoComplete="off" value={token} onChange={event => setToken(event.target.value)} required /></label>
        <button disabled={busy || !token}>Enqueue</button>
      </form>}
    </div> : null}
    {operations.length > 0 && <ul>
      {operations.slice(0, 5).map(item => <li key={item.operation_id}>
        {item.operation_id} · {String(item.state ?? "queued").replaceAll("_", " ").toLowerCase()}
        {item.provider_run_id ? " · run " + item.provider_run_id : ""}
        {item.verified ? " · verified" : item.unreconciled ? " · reconciliation required" : ""}
      </li>)}
    </ul>}
    {notice && <p role="status">{notice}</p>}
    {error && <p role="alert">{error}</p>}
  </details>;
}
