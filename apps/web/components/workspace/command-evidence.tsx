"use client";

import { useEffect, useState } from "react";
import { load } from "../../lib/workspace-api";

type CommandResult = {
  executable: string;
  args: string[];
  cwd?: string;
  execution_workspace_id?: string;
  started_at?: number;
  completed_at?: number;
  exit_code: number;
  duration_ms: number;
  timed_out: boolean;
  truncated: boolean;
  stdout: string;
  stderr: string;
};

type CommandReceipt = {
  id: string;
  status: string;
  device_name: string;
  result: { result: CommandResult | null; reason: string | null };
};

export function CommandEvidence({ base, conversation }: { base: string; conversation: string }) {
  const [receipts, setReceipts] = useState<CommandReceipt[]>([]);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    let lastJson = "[]";
    const refresh = async () => {
      if (typeof document !== "undefined" && document.hidden) return;
      try {
        const result = await load<CommandReceipt[]>(base + "/conversations/" +
          encodeURIComponent(conversation) + "/commands", controller.signal);
        if (active) {
          const nextJson = JSON.stringify(result);
          if (nextJson !== lastJson) { lastJson = nextJson; setReceipts(result); }
        }
      } catch {
        if (active && lastJson !== "[]") { lastJson = "[]"; setReceipts([]); }
      }
    };
    void refresh();
    window.addEventListener("focus", refresh);
    const timer = window.setInterval(refresh, 15000);
    return () => {
      active = false;
      controller.abort("unmount");
      window.clearInterval(timer);
      window.removeEventListener("focus", refresh);
    };
  }, [base, conversation]);

  if (!receipts.length) return null;
  return <section className="stack" aria-label="Command evidence">
    {receipts.map(receipt => {
      const result = receipt.result.result;
      return <article className="card stack" key={receipt.id}>
        <h2>Local Agent command</h2>
        <p role="status">{result?.timed_out ? "Timed out" : receipt.status}</p>
        {receipt.result.reason && <p>{receipt.result.reason}</p>}
        {result && <details>
          <summary>{[result.executable, ...(result.args ?? [])].join(" ")} · Exit code {result.exit_code}</summary>
          <dl className="patch-scope">
            <div><dt>Evidence ID</dt><dd><code>{receipt.id}</code></dd></div>
            <div><dt>Device</dt><dd>{receipt.device_name}</dd></div>
            <div><dt>Working directory</dt><dd><code>{result.cwd}</code></dd></div>
            <div><dt>Execution workspace</dt><dd><code>{result.execution_workspace_id}</code></dd></div>
            <div><dt>Duration</dt><dd>{result.duration_ms} ms</dd></div>
            {result.started_at && <div><dt>Started</dt><dd>{new Date(result.started_at * 1000).toLocaleString()}</dd></div>}
            {result.completed_at && <div><dt>Completed</dt><dd>{new Date(result.completed_at * 1000).toLocaleString()}</dd></div>}
            <div><dt>Verification</dt><dd>Recorded worker receipt</dd></div>
          </dl>
          {result.truncated && <p>Output truncated.</p>}
          {result.stdout && <><h3>Standard output</h3>
            <pre className="patch-content" tabIndex={0} aria-label="Standard output">{result.stdout}</pre></>}
          {result.stderr && <><h3>Standard error</h3>
            <pre className="patch-content" tabIndex={0} aria-label="Standard error">{result.stderr}</pre></>}
        </details>}
      </article>;
    })}
  </section>;
}
