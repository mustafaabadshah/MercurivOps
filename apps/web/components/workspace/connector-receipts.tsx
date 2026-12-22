"use client";

import { useEffect, useState } from "react";
import { load } from "../../lib/workspace-api";

type ReadReceipt = {
  operation_id: string;
  capability_id: string;
  verification: string;
  duration_ms: number;
  source_revision: string;
  evidence: string[];
  result: {
    server_identity: string;
    protocol_version: string;
    tool_schema_digest: string;
    path: string;
    requires_python: string | null;
    content_sha256: string;
  };
};

type MutationReceipt = {
  operation_id: string;
  capability_id: string;
  status: "SUCCEEDED" | "FAILED" | "RECONCILIATION_REQUIRED";
  verification: string;
  protocol_version: string;
  server_identity: string;
  tool_schema_digest: string;
  exec_workspace_id: string;
  before_sha256: string;
  after_sha256: string;
  requires_python: string | null;
  source_preserved: boolean;
};

type Receipt = ReadReceipt | MutationReceipt;

export function ConnectorReceipts({ base, conversation }: { base: string; conversation: string }) {
  const [receipts, setReceipts] = useState<Receipt[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    let lastJson = "[]";
    async function refresh() {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const rows = await load<Receipt[]>(base + "/conversations/" + encodeURIComponent(conversation) +
          "/connector-receipts", controller.signal);
        if (!controller.signal.aborted) {
          const nextJson = JSON.stringify(rows);
          if (nextJson !== lastJson) { lastJson = nextJson; setReceipts(rows); }
        }
      } catch {
        if (!controller.signal.aborted && lastJson !== "[]") { lastJson = "[]"; setReceipts([]); }
      }
    }
    void refresh();
    window.addEventListener("focus", refresh);
    const interval = window.setInterval(refresh, 15000);
    return () => {
      controller.abort("unmount");
      window.clearInterval(interval);
      window.removeEventListener("focus", refresh);
    };
  }, [base, conversation]);
  if (!receipts.length) return null;
  return <section className="stack" aria-label="Connector evidence">
    {receipts.map(receipt => {
      if ("exec_workspace_id" in receipt) {
        return <article key={receipt.operation_id} className="card stack">
          <h2>{receipt.status === "RECONCILIATION_REQUIRED" ? "MCP mutation reconciliation required" : "Verified MCP mutation"}</h2>
          <p>{receipt.exec_workspace_id} · {receipt.requires_python ?? "No Python version"} · {receipt.status}</p>
          <details>
            <summary>View MCP mutation receipt</summary>
            <dl className="patch-scope">
              <div><dt>Server</dt><dd>{receipt.server_identity}</dd></div>
              <div><dt>Protocol</dt><dd>{receipt.protocol_version}</dd></div>
              <div><dt>Tool</dt><dd>{receipt.capability_id}</dd></div>
              <div><dt>Verification</dt><dd>{receipt.verification} · Source preserved: {String(receipt.source_preserved)}</dd></div>
              <div><dt>Operation</dt><dd><code>{receipt.operation_id}</code></dd></div>
              <div><dt>Before hash</dt><dd><code>{receipt.before_sha256}</code></dd></div>
              <div><dt>After hash</dt><dd><code>{receipt.after_sha256}</code></dd></div>
              <div><dt>Schema hash</dt><dd><code>{receipt.tool_schema_digest}</code></dd></div>
            </dl>
          </details>
        </article>;
      }
      return <article key={receipt.operation_id} className="card stack">
        <h2>Verified MCP read</h2>
        <p>{receipt.result.path} · {receipt.result.requires_python ?? "No Python version declared"}</p>
        <details>
          <summary>View MCP receipt</summary>
          <dl className="patch-scope">
            <div><dt>Server</dt><dd>{receipt.result.server_identity}</dd></div>
            <div><dt>Protocol</dt><dd>{receipt.result.protocol_version}</dd></div>
            <div><dt>Tool</dt><dd>{receipt.capability_id}</dd></div>
            <div><dt>Verification</dt><dd>{receipt.verification} · {receipt.duration_ms} ms</dd></div>
            <div><dt>Operation</dt><dd><code>{receipt.operation_id}</code></dd></div>
            <div><dt>Snapshot</dt><dd><code>{receipt.evidence.join(", ")}</code></dd></div>
            <div><dt>Revision</dt><dd><code>{receipt.source_revision}</code></dd></div>
            <div><dt>Manifest hash</dt><dd><code>{receipt.result.content_sha256}</code></dd></div>
            <div><dt>Schema hash</dt><dd><code>{receipt.result.tool_schema_digest}</code></dd></div>
          </dl>
        </details>
      </article>;
    })}
  </section>;
}
