"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";

type CostLineItem = {
  resource_id: string;
  category: string;
  label: string;
  expenditure_kind: string;
  currency: string;
  billing_unit: string;
  known_monthly_usd: string | null;
  status: string;
  source_freshness: string;
  explanation: string;
};

type CostUnknown = {
  resource_id: string;
  missing_field: string;
  required_evidence: string;
  financial_relevance: string;
};

type CostEstimate = {
  estimate_id: string;
  requirements_revision: number;
  status: string;
  stale: boolean;
  currency: string;
  known_existing_monthly_usd: string;
  known_incremental_monthly_usd: string;
  known_monthly_subtotal_usd: string;
  known_annual_estimate_usd: string;
  one_time_migration_usd: string;
  usage_scenario: {
    revision: number;
    monthly_builds: number;
    storage_gb: string;
    existing_vps_monthly_usd: string | null;
  };
  budget_assessment: {
    budget_amount_usd: string | null;
    status: string;
    reason: string;
  };
  line_items: CostLineItem[];
  unknowns: CostUnknown[];
};

type CostListResponse = {
  latest: CostEstimate | null;
};

export function CostPanel({ base, projectId, owner }: { base: string; projectId: string; owner: boolean }) {
  const [estimate, setEstimate] = useState<CostEstimate | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [builds, setBuilds] = useState("120");
  const [storageGb, setStorageGb] = useState("10");
  const [existingVps, setExistingVps] = useState("");

  const refresh = useCallback(async () => {
    try {
      const res = await load<CostListResponse>(`${base}/projects/${projectId}/costs`);
      setEstimate(res.latest);
      if (res.latest) {
        setBuilds(String(res.latest.usage_scenario.monthly_builds));
        setStorageGb(String(res.latest.usage_scenario.storage_gb));
        setExistingVps(res.latest.usage_scenario.existing_vps_monthly_usd ?? "");
      }
      setErr("");
    } catch {
      setEstimate(null);
    }
  }, [base, projectId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function runEstimate() {
    setBusy(true);
    setErr("");
    try {
      const est = await post<CostEstimate>(`${base}/projects/${projectId}/costs/estimate`, {
        scenario: {
          monthly_builds: Number(builds) || 120,
          storage_gb: Number(storageGb) || 10,
          existing_vps_monthly_usd: existingVps.trim() ? Number(existingVps) : null,
        },
      });
      setEstimate(est);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Cost estimation failed");
    } finally {
      setBusy(false);
    }
  }

  async function recalcScenario() {
    if (!estimate) return;
    setBusy(true);
    setErr("");
    try {
      const est = await post<CostEstimate>(`${base}/projects/${projectId}/costs/${estimate.estimate_id}/scenario`, {
        monthly_builds: Number(builds) || 120,
        storage_gb: Number(storageGb) || 10,
        existing_vps_monthly_usd: existingVps.trim() ? Number(existingVps) : null,
      });
      setEstimate(est);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Scenario recalculation failed");
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Pricing and cost intelligence" className="mv-card" style={{ padding: "12px 14px", marginBottom: 10 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <div>
          <strong style={{ fontSize: 13 }}>Cost estimates</strong>
          {estimate && (
            <span style={{ marginLeft: 8, fontSize: 11, opacity: 0.85 }}>
              {estimate.stale ? "STALE" : estimate.status} · Budget: {estimate.budget_assessment.status} · Scenario v{estimate.usage_scenario.revision}
            </span>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {estimate && (
            <button type="button" className="mv-btn-ghost" onClick={() => setExpanded((v) => !v)}>
              {expanded ? "Hide cost details" : "Inspect cost breakdown"}
            </button>
          )}
          {owner && (
            <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void runEstimate()}>
              {busy ? "Estimating..." : "Estimate cost"}
            </button>
          )}
        </div>
      </div>

      {err && <p style={{ color: "var(--mv-danger)", fontSize: 12, marginTop: 6 }}>{err}</p>}

      {estimate && (
        <div style={{ marginTop: 8, fontSize: 12 }}>
          <div style={{ display: "flex", gap: 14, flexWrap: "wrap" }}>
            <span>Known monthly subtotal: <strong>${estimate.known_monthly_subtotal_usd}</strong></span>
            <span>Existing: <strong>${estimate.known_existing_monthly_usd}</strong></span>
            <span>Incremental: <strong>${estimate.known_incremental_monthly_usd}</strong></span>
            <span>Annual (extrapolated): <strong>${estimate.known_annual_estimate_usd}</strong></span>
            <span>Unknowns: <strong>{estimate.unknowns.length}</strong></span>
          </div>
          <p style={{ marginTop: 4, opacity: 0.85 }}>{estimate.budget_assessment.reason}</p>

          {owner && (
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 8 }}>
              <label style={{ fontSize: 11 }}>
                Monthly builds
                <input
                  aria-label="Monthly builds"
                  type="number"
                  min={0}
                  value={builds}
                  onChange={(e) => setBuilds(e.target.value)}
                  style={{ width: 64, marginLeft: 4 }}
                />
              </label>
              <label style={{ fontSize: 11 }}>
                Storage GB
                <input
                  aria-label="Storage GB"
                  type="number"
                  min={0}
                  value={storageGb}
                  onChange={(e) => setStorageGb(e.target.value)}
                  style={{ width: 60, marginLeft: 4 }}
                />
              </label>
              <label style={{ fontSize: 11 }}>
                Existing VPS $/mo
                <input
                  aria-label="Existing VPS monthly USD"
                  type="number"
                  min={0}
                  placeholder="unknown"
                  value={existingVps}
                  onChange={(e) => setExistingVps(e.target.value)}
                  style={{ width: 72, marginLeft: 4 }}
                />
              </label>
              <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void recalcScenario()}>
                Recalculate scenario
              </button>
            </div>
          )}

          {expanded && (
            <div style={{ marginTop: 8, borderTop: "1px solid var(--mv-border)", paddingTop: 8 }}>
              <div style={{ fontWeight: 600, marginBottom: 4 }}>Line Items</div>
              <ul style={{ margin: 0, paddingLeft: 16 }}>
                {estimate.line_items.map((li) => (
                  <li key={li.resource_id}>
                    <strong>{li.label}</strong> ({li.expenditure_kind}) — {li.known_monthly_usd !== null ? `$${li.known_monthly_usd}/mo` : "UNKNOWN"} [{li.status}, {li.source_freshness}]
                  </li>
                ))}
              </ul>
              {estimate.unknowns.length > 0 && (
                <>
                  <div style={{ fontWeight: 600, marginTop: 6, marginBottom: 4 }}>Material Unknowns</div>
                  <ul style={{ margin: 0, paddingLeft: 16 }}>
                    {estimate.unknowns.map((u, idx) => (
                      <li key={`${u.resource_id}-${idx}`}>
                        {u.missing_field} ({u.financial_relevance}): {u.required_evidence}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
