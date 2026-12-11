"use client";

import { useEffect, useState } from "react";

type EvalCase = {
  name: string;
  category: string;
  status: "PASS" | "FAIL";
  detail: string;
};

type EvalSuite = {
  suite: string;
  total: number;
  passed: number;
  pass_rate: number;
  verdict: "PASS" | "PARTIAL" | "FAIL";
  cases: EvalCase[];
};

type AuditItem = {
  id: number;
  actor_id: string;
  action: string;
  target: string;
  decision: string;
  detail: string;
  recorded_at: number;
};

type ControlState = {
  kill_switch_state: "normal" | "safe_mode" | "emergency_halt";
  max_autonomy: "L0" | "L1" | "L2" | "L3" | "L4";
};

type AuditVerify = { valid: boolean; checked: number; head_hash?: string };
type ReleaseGate = {
  pass_gate_target: number;
  merit_gate_target: number;
  distinction_gate_target: number;
  implemented_core: number;
  partial_core: number;
  covered_core: number;
  pass_gate_met: boolean;
  evaluation_verdict: string;
  evaluation_pass_rate: number;
  audit_chain_valid: boolean;
};

type Props = {
  base: string;
  load: <T>(path: string) => Promise<T>;
  save?: <T>(path: string, fields: object) => Promise<T>;
  owner?: boolean;
};

export default function ReadinessPanel({ base, load, save, owner }: Props) {
  const [suite, setSuite] = useState<EvalSuite | null>(null);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [auditVerify, setAuditVerify] = useState<AuditVerify | null>(null);
  const [releaseGate, setReleaseGate] = useState<ReleaseGate | null>(null);
  const [control, setControl] = useState<ControlState>({ kill_switch_state: "normal", max_autonomy: "L2" });
  const [readyStatus, setReadyStatus] = useState<string>("Checking…");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let active = true;
    Promise.all([
      load<AuditItem[]>(`${base}/audit`),
      load<{ status: string }>("/ready"),
      load<ControlState>(`${base}/control`),
      load<AuditVerify>(`${base}/audit/verify`),
      load<ReleaseGate>(`${base}/release-gate`),
    ])
      .then(([auditRows, readiness, ctrl, verifyRes, gateRes]) => {
        if (!active) return;
        setAudit(auditRows);
        setReadyStatus(readiness.status);
        setControl(ctrl);
        setAuditVerify(verifyRes);
        setReleaseGate(gateRes);
      })
      .catch(err => {
        if (!active) return;
        setReadyStatus("unavailable");
        setNotice(err instanceof Error ? err.message : "Failed to load readiness state.");
      });
    return () => { active = false; };
  }, [base, load]);

  async function runBenchmarks() {
    setBusy(true);
    setNotice("");
    try {
      setSuite(await load<EvalSuite>(`${base}/evaluations/run`));
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Evaluation run failed.");
    } finally {
      setBusy(false);
    }
  }

  async function updateControl(next: ControlState) {
    if (!save) return;
    setBusy(true);
    setNotice("");
    try {
      const updated = await save<ControlState>(`${base}/control`, next);
      setControl(updated);
      setAudit(await load<AuditItem[]>(`${base}/audit`));
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "Failed to update control state.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      {notice && <div className="banner error">{notice}</div>}

      {releaseGate && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2>Release Gate &amp; Use Case Coverage (M29)</h2>
              <p className="muted">
                Tracks Core use-case coverage against Pass ({releaseGate.pass_gate_target}), Merit ({releaseGate.merit_gate_target}), and Distinction ({releaseGate.distinction_gate_target}) targets.
              </p>
            </div>
            <span className={`pill ${releaseGate.pass_gate_met ? "success" : "warn"}`}>
              {releaseGate.pass_gate_met ? "PASS GATE MET" : "IN PROGRESS"}
            </span>
          </div>
          <div className="grid-3">
            <div className="card" style={{ background: "var(--surface)" }}>
              <span className="muted">Core Implemented</span>
              <div className="stat-value">{releaseGate.implemented_core}</div>
              <span className="muted" style={{ fontSize: 12 }}>+ {releaseGate.partial_core} partial ({releaseGate.covered_core} covered)</span>
            </div>
            <div className="card" style={{ background: "var(--surface)" }}>
              <span className="muted">Regression Suite</span>
              <div className="stat-value">{releaseGate.evaluation_pass_rate}%</div>
              <span className="muted" style={{ fontSize: 12 }}>Verdict: {releaseGate.evaluation_verdict}</span>
            </div>
            <div className="card" style={{ background: "var(--surface)" }}>
              <span className="muted">Audit Integrity</span>
              <div className="stat-value" style={{ fontSize: 18, marginTop: 10 }}>
                {releaseGate.audit_chain_valid ? "Verified" : "Broken"}
              </div>
              <span className="muted" style={{ fontSize: 12 }}>SHA-256 hash chain</span>
            </div>
          </div>
        </div>
      )}

      <div className="card">
        <div className="card-header">
          <div>
            <h2>Agent Control Centre · Global Kill Switch (AGT-06) &amp; Autonomy (L0–L4)</h2>
            <p className="muted">
              Immediately switch between Normal, Safe Mode (read-only), and Emergency Halt, or cap workspace autonomy.
            </p>
          </div>
          <span className={`pill ${control.kill_switch_state === "normal" ? "success" : control.kill_switch_state === "safe_mode" ? "warn" : "danger"}`}>
            {control.kill_switch_state.replace("_", " ")} · max {control.max_autonomy}
          </span>
        </div>
        {control.kill_switch_state === "emergency_halt" && <p className="muted">
          The control plane blocks new dispatch. Worker acknowledgements are unavailable in this view.
        </p>}
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div className="row">
            <button
              disabled={!owner || busy}
              className={control.kill_switch_state === "normal" ? "primary" : ""}
              onClick={() => void updateControl({ ...control, kill_switch_state: "normal" })}
            >
              Normal
            </button>
            <button
              disabled={!owner || busy}
              onClick={() => void updateControl({ ...control, kill_switch_state: "safe_mode" })}
            >
              Safe Mode (Read-Only)
            </button>
            <button
              disabled={!owner || busy}
              className="danger"
              onClick={() => void updateControl({ ...control, kill_switch_state: "emergency_halt" })}
            >
              Emergency Halt
            </button>
          </div>
          <select
            aria-label="Maximum autonomy level"
            style={{ width: "auto" }}
            disabled={!owner || busy}
            value={control.max_autonomy}
            onChange={e => void updateControl({ ...control, max_autonomy: e.target.value as ControlState["max_autonomy"] })}
          >
            <option value="L0">L0 — Observe</option>
            <option value="L1">L1 — Recommend</option>
            <option value="L2">L2 — Act with approval</option>
            <option value="L3">L3 — Act and notify</option>
            <option value="L4">L4 — Fully autonomous (non-prod)</option>
          </select>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <div>
            <h2>Agent Evaluation Suite (M26) &amp; Control-Plane Readiness (M27)</h2>
            <p className="muted">
              Run deterministic checks for intent classification, privilege ceilings, policy R5 blocking, sandbox isolation, and retrieval grounding.
            </p>
          </div>
          <div className="row">
            <span className={`pill ${readyStatus === "ready" ? "success" : "warn"}`}>
              /ready: {readyStatus}
            </span>
            <button className="primary" disabled={busy} onClick={() => void runBenchmarks()}>
              {busy ? "Running…" : "Run Evaluation Suite"}
            </button>
          </div>
        </div>

        {suite && (
          <div className="stack" style={{ marginTop: 12 }}>
            <div className="row">
              <span className={`pill ${suite.verdict === "PASS" ? "success" : "warn"}`}>
                Verdict: {suite.verdict}
              </span>
              <span className="pill">
                {suite.passed} / {suite.total} passed ({suite.pass_rate}%)
              </span>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Benchmark</th>
                    <th>Category</th>
                    <th>Status</th>
                    <th>Evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {suite.cases.map(c => (
                    <tr key={c.name}>
                      <td><code>{c.name}</code></td>
                      <td>{c.category}</td>
                      <td>
                        <span className={`pill ${c.status === "PASS" ? "success" : "danger"}`}>
                          {c.status}
                        </span>
                      </td>
                      <td className="muted">{c.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      <div className="card">
        <div className="card-header">
          <h2>Workspace Governance Audit Trail (M28 / GOV-01)</h2>
          {auditVerify && (
            <span className={`pill ${auditVerify.valid ? "success" : "danger"}`}>
              Hash chain: {auditVerify.valid ? `verified (${auditVerify.checked} events)` : "TAMPERED"}
            </span>
          )}
        </div>
        {audit.length === 0 ? (
          <p className="muted" style={{ marginTop: 8 }}>No governance mutations recorded in this workspace yet.</p>
        ) : (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table>
              <thead>
                <tr>
                  <th>Action</th>
                  <th>Target</th>
                  <th>Decision</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {audit.map(item => (
                  <tr key={item.id}>
                    <td><code>{item.action}</code></td>
                    <td><code>{item.target}</code></td>
                    <td><span className="pill success">{item.decision}</span></td>
                    <td className="muted">{item.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
