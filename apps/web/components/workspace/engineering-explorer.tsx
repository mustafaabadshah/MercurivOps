"use client";

import { useCallback, useEffect, useState } from "react";
import { load, post } from "../../lib/workspace-api";
import { ArchitecturePanel } from "./architecture-panel";
import { ArtifactPanel } from "./artifact-panel";
import { CostPanel } from "./cost-panel";
import { EvaluationPanel } from "./evaluation-panel";
import { PipelinePanel } from "./pipeline-panel";
import { RequirementsPanel } from "./requirements-panel";
import { WorkflowPanel } from "./workflow-panel";

type ComparisonAlternative = {
  identity: {
    candidate_id: string;
    architecture_candidate_id: string;
    pipeline_candidate_id: string;
  };
  title: string;
  architecture_family: string;
  deployment_topology: string;
  ci_engine: string;
  ranking_group: string;
  technical_compatibility: string;
  operational_availability: string;
  pareto_status: string;
  preserved_resources: string[];
  operational_prerequisites: string[];
  cost_summary: {
    status: string;
    known_existing_monthly_usd?: string;
    known_incremental_monthly_usd?: string;
    known_monthly_subtotal_usd?: string;
    unknowns_count?: number | null;
    budget_status?: string;
  };
  artifact_summary: {
    status: string;
    artifact_count: number;
  };
  evidence: Array<{
    evidence_id: string;
    kind: string;
    source_label: string;
    provenance: string;
    summary: string;
  }>;
};

type ComparisonSnapshot = {
  comparison_id: string;
  requirements_revision: number;
  preference_profile_name: string;
  stale: boolean;
  coverage: {
    evaluated_alternatives: number;
    included_alternatives: number;
    without_artifacts: number;
    without_costs: number;
  };
  alternatives: ComparisonAlternative[];
  differences: Array<{
    dimension: string;
    value_a: string;
    value_b: string;
    material_impact: string;
  }>;
};

type DecisionRecord = {
  decision_id: string;
  revision: number;
  selected_title: string;
  status: string;
  stale: boolean;
  unresolved_prerequisites: string[];
  selected_identity: { candidate_id: string };
};

type WorkflowReceipt = {
  workflow_id: string;
  status: string;
  stale: boolean;
  requirements_revision: number;
  recommended_candidate_id: string | null;
  stage_receipts: Array<{ stage: string; status: string; reused: boolean }>;
  unresolved_prerequisites: string[];
};

type GitHubStatus = {
  connected: boolean;
  mode: string;
  repository_id: number | null;
  repository_name: string | null;
  default_branch?: string;
  head_commit?: string;
  revoked: boolean;
  pulls: Array<{ pr_number: number; title: string; state: string; html_url: string; head_branch: string; head_sha: string }>;
  runs: Array<{ id: number; name: string; status: string; conclusion: string | null; html_url: string }>;
};

type GitHubProposalView = {
  proposal_id: string;
  repository_name: string;
  base_branch: string;
  base_commit: string;
  target_branch: string;
  proposal_digest: string;
  status: string;
  files: Array<{ path: string; action: string; proposed_sha256: string; diff: string }>;
};

type JenkinsStatus = {
  connected: boolean;
  mode: string;
  revoked: boolean;
  controller_url?: string;
  version?: string;
  jobs: Array<{ name: string; fullName: string; buildable: boolean }>;
  builds: Array<{ number: number; result: string | null; building: boolean; url: string }>;
};

type JenkinsProposalView = {
  proposal_id: string;
  job_path: string;
  config_fingerprint: string;
  parameters: Record<string, unknown>;
  status: string;
};

export function EngineeringExplorer({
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
  const [comparison, setComparison] = useState<ComparisonSnapshot | null>(null);
  const [decision, setDecision] = useState<DecisionRecord | null>(null);
  const [workflow, setWorkflow] = useState<WorkflowReceipt | null>(null);
  const [ghStatus, setGhStatus] = useState<GitHubStatus | null>(null);
  const [ghProposals, setGhProposals] = useState<GitHubProposalView[]>([]);
  const [ghLogs, setGhLogs] = useState<string>("");
  const [jkStatus, setJkStatus] = useState<JenkinsStatus | null>(null);
  const [jkProposals, setJkProposals] = useState<JenkinsProposalView[]>([]);
  const [glStatus, setGlStatus] = useState<{ connected: boolean; mode: string; project_path?: string } | null>(null);
  const [glProposal, setGlProposal] = useState<{ proposal_id: string; status: string } | null>(null);
  const [glResult, setGlResult] = useState("");
  const [azStatus, setAzStatus] = useState<{ connected: boolean; mode: string; az_project?: string } | null>(null);
  const [azProposal, setAzProposal] = useState<{ proposal_id: string; status: string } | null>(null);
  const [azResult, setAzResult] = useState("");
  const [cntStatus, setCntStatus] = useState<{ connected: boolean; mode: string; runtime?: { runtime_kind: string; version: string } } | null>(null);
  const [cntResult, setCntResult] = useState("");
  const [toolReady, setToolReady] = useState<{ device_authorized: boolean; authorized_device_id: string | null; assessments: Array<{ tool_id: string; status: string; recommended_strategy: string }> } | null>(null);
  const [toolResult, setToolResult] = useState("");
  const [sshStatus, setSshStatus] = useState<{ connected: boolean; mode: string; active_connection?: { host: string; username: string; host_identity?: { fingerprint_sha256: string } } | null } | null>(null);
  const [sshResult, setSshResult] = useState("");
  const [iacStatus, setIacStatus] = useState<{ ready: boolean; engine: string; state?: { serial: number; resource_count: number } | null } | null>(null);
  const [iacResult, setIacResult] = useState("");
  const [jkEvidence, setJkEvidence] = useState<string>("");
  const [pref, setPref] = useState("balanced");
  const [builds, setBuilds] = useState("240");
  const [existingVps, setExistingVps] = useState("10");
  const [showEvidenceFor, setShowEvidenceFor] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const refresh = useCallback(async () => {
    try {
      const [cRes, dRes, wRes, gRes, gpRes, jRes, jpRes, glRes, azRes, cntRes, tlRes, sshRes, iacRes] = await Promise.all([
        load<{ latest: ComparisonSnapshot | null }>(`${base}/projects/${projectId}/comparisons`),
        load<{ latest: DecisionRecord | null }>(`${base}/projects/${projectId}/decisions`),
        load<{ latest: WorkflowReceipt | null }>(`${base}/projects/${projectId}/workflow`),
        load<GitHubStatus>(`${base}/projects/${projectId}/github/status`).catch(() => null),
        load<{ proposals: GitHubProposalView[] }>(`${base}/projects/${projectId}/github/proposals`).catch(() => ({ proposals: [] })),
        load<JenkinsStatus>(`${base}/projects/${projectId}/jenkins/status`).catch(() => null),
        load<{ proposals: JenkinsProposalView[] }>(`${base}/projects/${projectId}/jenkins/proposals`).catch(() => ({ proposals: [] })),
        load<{ connected: boolean; mode: string; project_path?: string }>(`${base}/projects/${projectId}/gitlab/status`).catch(() => null),
        load<{ connected: boolean; mode: string; az_project?: string }>(`${base}/projects/${projectId}/azure-devops/status`).catch(() => null),
        load<{ connected: boolean; mode: string; runtime?: { runtime_kind: string; version: string } }>(`${base}/projects/${projectId}/containers/status`).catch(() => null),
        load<{ device_authorized: boolean; authorized_device_id: string | null; assessments: Array<{ tool_id: string; status: string; recommended_strategy: string }> }>(`${base}/projects/${projectId}/tools/readiness`).catch(() => null),
        load<{ connected: boolean; mode: string; active_connection?: { host: string; username: string; host_identity?: { fingerprint_sha256: string } } | null }>(`${base}/projects/${projectId}/ssh/status`).catch(() => null),
        load<{ ready: boolean; engine: string; state?: { serial: number; resource_count: number } | null }>(`${base}/projects/${projectId}/iac/status`).catch(() => null),
      ]);
      setComparison(cRes.latest);
      setDecision(dRes.latest);
      setWorkflow(wRes.latest);
      setGhStatus(gRes);
      setGhProposals(gpRes?.proposals ?? []);
      setJkStatus(jRes);
      setJkProposals(jpRes?.proposals ?? []);
      setGlStatus(glRes);
      setAzStatus(azRes);
      setCntStatus(cntRes);
      setToolReady(tlRes);
      setSshStatus(sshRes);
      setIacStatus(iacRes);
      if (cRes.latest?.preference_profile_name) {
        setPref(cRes.latest.preference_profile_name);
      }
      setErr("");
    } catch {
      setComparison(null);
      setDecision(null);
    }
  }, [base, projectId]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  async function runWorkflow() {
    setBusy(true);
    setErr("");
    try {
      const wf = await post<WorkflowReceipt>(`${base}/projects/${projectId}/workflow/recommend`, {
        intent: "full_recommendation",
        conversation_id: conversationId,
      });
      setWorkflow(wf);
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Recommendation workflow failed");
    } finally {
      setBusy(false);
    }
  }

  async function buildComparison() {
    setBusy(true);
    setErr("");
    try {
      const res = await post<ComparisonSnapshot>(`${base}/projects/${projectId}/comparisons`, {});
      setComparison(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Comparison failed");
    } finally {
      setBusy(false);
    }
  }

  async function rerankComparison() {
    if (!comparison) return;
    setBusy(true);
    setErr("");
    try {
      const res = await post<ComparisonSnapshot>(
        `${base}/projects/${projectId}/comparisons/${comparison.comparison_id}/preferences`,
        { preference_profile_name: pref },
      );
      setComparison(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Re-ranking failed");
    } finally {
      setBusy(false);
    }
  }

  async function recalcComparisonScenario() {
    if (!comparison) return;
    setBusy(true);
    setErr("");
    try {
      const res = await post<ComparisonSnapshot>(
        `${base}/projects/${projectId}/comparisons/${comparison.comparison_id}/scenario`,
        {
          monthly_builds: Number(builds) || 240,
          existing_vps_monthly_usd: existingVps.trim() ? Number(existingVps) : null,
        },
      );
      setComparison(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Scenario recalculation failed");
    } finally {
      setBusy(false);
    }
  }

  async function selectAlternative(candidateId: string) {
    if (!comparison) return;
    setBusy(true);
    setErr("");
    try {
      const res = await post<DecisionRecord>(`${base}/projects/${projectId}/decisions/select`, {
        comparison_id: comparison.comparison_id,
        candidate_id: candidateId,
      });
      setDecision(res);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Selection failed");
    } finally {
      setBusy(false);
    }
  }

  async function prepareGitHubProposal() {
    setBusy(true);
    setErr("");
    try {
      await post<GitHubProposalView>(`${base}/projects/${projectId}/github/proposals`, {
        target_branch: "mercurivops/ci-update",
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "GitHub proposal failed");
    } finally {
      setBusy(false);
    }
  }

  async function approveGitHubProposal(proposalId: string) {
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/projects/${projectId}/github/proposals/${proposalId}/approve`, {
        approved_operations: ["github.branch.create", "github.commit.create", "github.pull.create"],
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "GitHub approval failed");
    } finally {
      setBusy(false);
    }
  }

  async function executeGitHubProposal(proposalId: string) {
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/projects/${projectId}/github/proposals/${proposalId}/execute`, {
        operation_id: `op_${proposalId}`,
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "GitHub execution failed");
    } finally {
      setBusy(false);
    }
  }

  async function loadGitHubLogs(runId: number) {
    try {
      const res = await load<{ logs: { excerpt: string } }>(`${base}/projects/${projectId}/github/runs/${runId}/logs`);
      setGhLogs(res.logs.excerpt);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load CI logs");
    }
  }

  async function prepareJenkinsProposal() {
    setBusy(true);
    setErr("");
    try {
      await post<JenkinsProposalView>(`${base}/projects/${projectId}/jenkins/proposals`, {
        job_path: jkStatus?.jobs[0]?.fullName ?? "example-api/CI",
        parameters: { ENVIRONMENT: "test", GIT_COMMIT: "a31e9f2c1b4d" },
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Jenkins proposal failed");
    } finally {
      setBusy(false);
    }
  }

  async function approveJenkinsProposal(proposalId: string) {
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/projects/${projectId}/jenkins/proposals/${proposalId}/approve`, {
        approved_operations: ["jenkins.build.schedule", "jenkins.queue.cancel", "jenkins.build.stop"],
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Jenkins approval failed");
    } finally {
      setBusy(false);
    }
  }

  async function executeJenkinsProposal(proposalId: string) {
    setBusy(true);
    setErr("");
    try {
      await post(`${base}/projects/${projectId}/jenkins/proposals/${proposalId}/execute`, {
        operation_id: `op_${proposalId}`,
      });
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Jenkins build scheduling failed");
    } finally {
      setBusy(false);
    }
  }

  async function loadJenkinsEvidence(buildNumber: number) {
    try {
      const res = await load<{ logs: { excerpt: string }; tests: { total: number; passed: number; failed: number } }>(
        `${base}/projects/${projectId}/jenkins/builds/${buildNumber}/evidence`,
      );
      setJkEvidence(`Tests: ${res.tests.passed}/${res.tests.total} passed\n${res.logs.excerpt}`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Failed to load Jenkins build evidence");
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <WorkflowPanel key={projectId + "-p71"} base={base} projectId={projectId} owner={owner} />
      <section aria-label="Comparative architecture explorer" className="mv-card" style={{ padding: "12px 14px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <div>
            <strong style={{ fontSize: 13 }}>Architecture comparison</strong>
            {comparison && (
              <span style={{ marginLeft: 8, fontSize: 11, opacity: 0.85 }}>
                {comparison.stale ? "STALE" : `Req rev ${comparison.requirements_revision}`} · {comparison.coverage.included_alternatives}/{comparison.coverage.evaluated_alternatives} alternatives · Pref: {comparison.preference_profile_name}
              </span>
            )}
          </div>
          {owner && (
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void runWorkflow()}>
                {busy ? "Working..." : "Run recommendation"}
              </button>
              <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void buildComparison()}>
                {busy ? "Comparing..." : "Compare alternatives"}
              </button>
            </div>
          )}
        </div>

        {workflow && (
          <div style={{ marginTop: 6, fontSize: 11, opacity: 0.85 }}>
            Workflow: <strong>{workflow.stale ? "STALE" : workflow.status}</strong> · Stages: {workflow.stage_receipts.map((s) => `${s.stage}${s.reused ? "(reused)" : ""}`).join(" → ")}
          </div>
        )}

        {err && <p style={{ color: "var(--mv-danger)", fontSize: 12, marginTop: 6 }}>{err}</p>}

        {decision && (
          <div style={{ marginTop: 8, padding: "8px 10px", borderRadius: 6, border: "1px solid var(--mv-border)", fontSize: 12 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span>
                Selected design: <strong>{decision.selected_title}</strong> ({decision.stale ? "STALE" : decision.status} · Rev {decision.revision})
              </span>
              {!decision.stale && decision.status !== "BLOCKED" && (
                <a
                  href={`${base}/projects/${projectId}/decisions/${decision.decision_id}/package`}
                  className="mv-btn-ghost"
                  style={{ fontSize: 11, textDecoration: "none" }}
                >
                  Export package
                </a>
              )}
            </div>
            <div style={{ fontSize: 11, opacity: 0.8, marginTop: 3 }}>
              Selection records your engineering choice only; deployment requires separate governed approval.
            </div>
          </div>
        )}

        {comparison && (
          <div style={{ marginTop: 8, fontSize: 12 }}>
            {owner && (
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginBottom: 8 }}>
                <label style={{ fontSize: 11 }}>
                  Preference
                  <select aria-label="Comparison preference" value={pref} onChange={(e) => setPref(e.target.value)} style={{ marginLeft: 4 }}>
                    <option value="balanced">balanced</option>
                    <option value="minimize_cost">minimize_cost</option>
                    <option value="maximize_reliability">maximize_reliability</option>
                  </select>
                </label>
                <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void rerankComparison()}>
                  Re-rank comparison
                </button>
                <label style={{ fontSize: 11 }}>
                  Builds/mo
                  <input aria-label="Comparison monthly builds" type="number" min={0} value={builds} onChange={(e) => setBuilds(e.target.value)} style={{ width: 60, marginLeft: 4 }} />
                </label>
                <label style={{ fontSize: 11 }}>
                  Existing VPS $/mo
                  <input aria-label="Comparison existing VPS" type="number" min={0} value={existingVps} onChange={(e) => setExistingVps(e.target.value)} style={{ width: 60, marginLeft: 4 }} />
                </label>
                <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void recalcComparisonScenario()}>
                  Recalculate comparison
                </button>
              </div>
            )}

            <div style={{ display: "grid", gap: 6 }}>
              {comparison.alternatives.slice(0, 6).map((alt) => (
                <div key={alt.identity.candidate_id} style={{ padding: "8px 10px", borderRadius: 6, border: "1px solid var(--mv-border)" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <div>
                      <strong>{alt.title}</strong>{" "}
                      <span style={{ fontSize: 11, opacity: 0.8 }}>
                        [{alt.ranking_group} · {alt.ci_engine} · {alt.deployment_topology}]
                      </span>
                    </div>
                    <div style={{ display: "flex", gap: 6 }}>
                      <button
                        type="button"
                        className="mv-btn-ghost"
                        onClick={() => setShowEvidenceFor((v) => (v === alt.identity.candidate_id ? null : alt.identity.candidate_id))}
                      >
                        {showEvidenceFor === alt.identity.candidate_id ? "Hide evidence" : "Inspect evidence"}
                      </button>
                      {owner && alt.ranking_group !== "REJECTED_EXCLUDED" && alt.ranking_group !== "STALE" && (
                        <button
                          type="button"
                          className="mv-btn-primary"
                          disabled={busy}
                          onClick={() => void selectAlternative(alt.identity.candidate_id)}
                        >
                          Select design
                        </button>
                      )}
                    </div>
                  </div>
                  <div style={{ fontSize: 11, opacity: 0.85, marginTop: 4 }}>
                    Cost: {alt.cost_summary.status}
                    {alt.cost_summary.known_monthly_subtotal_usd ? ` ($${alt.cost_summary.known_monthly_subtotal_usd}/mo subtotal)` : ""} · Artifacts: {alt.artifact_summary.status}
                  </div>
                  {showEvidenceFor === alt.identity.candidate_id && (
                    <ul style={{ margin: "6px 0 0", paddingLeft: 16, fontSize: 11 }}>
                      {alt.evidence.map((ev) => (
                        <li key={ev.evidence_id}>
                          [{ev.provenance}] {ev.source_label}: {ev.summary}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}
      </section>

      {ghStatus && (
        <section aria-label="GitHub engineering execution" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <div>
              <strong style={{ fontSize: 13 }}>GitHub Engineering & Actions (M50)</strong>
              <span style={{ marginLeft: 8, fontSize: 11, opacity: 0.85 }}>
                {ghStatus.revoked
                  ? "REVOKED"
                  : ghStatus.connected
                    ? `${ghStatus.repository_name ?? "Connected"} (${ghStatus.mode})`
                    : `Disconnected (${ghStatus.mode})`}
              </span>
            </div>
            {owner && ghStatus.connected && !ghStatus.revoked && (
              <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void prepareGitHubProposal()}>
                Prepare GitHub PR proposal
              </button>
            )}
          </div>
          {ghProposals.slice(0, 1).map((p) => (
            <div key={p.proposal_id} style={{ marginTop: 8, padding: "8px 10px", borderRadius: 6, border: "1px solid var(--mv-border)", fontSize: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span>
                  Proposal <strong>{p.proposal_id}</strong> ({p.status}) · {p.base_branch} → {p.target_branch} · {p.files.map((f) => f.path).join(", ")}
                </span>
                {owner && (
                  <div style={{ display: "flex", gap: 6 }}>
                    {p.status === "PROPOSED" && (
                      <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void approveGitHubProposal(p.proposal_id)}>
                        Approve exact proposal
                      </button>
                    )}
                    {p.status === "APPROVED" && (
                      <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void executeGitHubProposal(p.proposal_id)}>
                        Execute approved branch, commit & PR
                      </button>
                    )}
                  </div>
                )}
              </div>
              {p.files[0]?.diff && (
                <pre style={{ marginTop: 6, fontSize: 11, overflowX: "auto", maxHeight: 120 }}>{p.files[0].diff}</pre>
              )}
            </div>
          ))}
          {ghStatus.pulls.length > 0 && (
            <div style={{ marginTop: 8, fontSize: 12 }}>
              {ghStatus.pulls.map((pr) => (
                <div key={pr.pr_number}>
                  PR #{pr.pr_number} ({pr.state}): <strong>{pr.title}</strong> · {pr.head_branch} ({pr.head_sha.slice(0, 8)})
                </div>
              ))}
            </div>
          )}
          {ghStatus.runs.length > 0 && (
            <div style={{ marginTop: 6, fontSize: 11, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <span>
                Actions Run #{ghStatus.runs[ghStatus.runs.length - 1].id}: {ghStatus.runs[ghStatus.runs.length - 1].status} /{" "}
                {ghStatus.runs[ghStatus.runs.length - 1].conclusion ?? "pending"}
              </span>
              <button
                type="button"
                className="mv-btn-ghost"
                onClick={() => void loadGitHubLogs(ghStatus.runs[ghStatus.runs.length - 1].id)}
              >
                Inspect bounded CI logs
              </button>
            </div>
          )}
          {ghLogs && <pre style={{ marginTop: 6, fontSize: 11, overflowX: "auto", maxHeight: 120 }}>{ghLogs}</pre>}
        </section>
      )}

      {jkStatus && (
        <section aria-label="Jenkins engineering execution" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <div>
              <strong style={{ fontSize: 13 }}>Jenkins Engineering & Builds (M51)</strong>
              <span style={{ marginLeft: 8, fontSize: 11, opacity: 0.85 }}>
                {jkStatus.revoked
                  ? "REVOKED"
                  : jkStatus.connected
                    ? `${jkStatus.controller_url ?? "Connected"} (${jkStatus.mode})`
                    : `Disconnected (${jkStatus.mode})`}
              </span>
            </div>
            {owner && jkStatus.connected && !jkStatus.revoked && (
              <button type="button" className="mv-btn-ghost" disabled={busy} onClick={() => void prepareJenkinsProposal()}>
                Prepare Jenkins build proposal
              </button>
            )}
          </div>
          {jkProposals.slice(0, 1).map((p) => (
            <div key={p.proposal_id} style={{ marginTop: 8, padding: "8px 10px", borderRadius: 6, border: "1px solid var(--mv-border)", fontSize: 12 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span>
                  Jenkins Proposal <strong>{p.proposal_id}</strong> ({p.status}) · {p.job_path} · cfg:{p.config_fingerprint.slice(0, 8)}
                </span>
                {owner && (
                  <div style={{ display: "flex", gap: 6 }}>
                    {p.status === "PROPOSED" && (
                      <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void approveJenkinsProposal(p.proposal_id)}>
                        Approve exact build
                      </button>
                    )}
                    {p.status === "APPROVED" && (
                      <button type="button" className="mv-btn-primary" disabled={busy} onClick={() => void executeJenkinsProposal(p.proposal_id)}>
                        Dispatch approved Jenkins build
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          ))}
          {jkStatus.builds.length > 0 && (
            <div style={{ marginTop: 6, fontSize: 11, display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <span>
                Jenkins Build #{jkStatus.builds[0].number}: {jkStatus.builds[0].building ? "RUNNING" : jkStatus.builds[0].result ?? "UNKNOWN"}
              </span>
              <button type="button" className="mv-btn-ghost" onClick={() => void loadJenkinsEvidence(jkStatus.builds[0].number)}>
                Inspect bounded Jenkins logs & tests
              </button>
            </div>
          )}
          {jkEvidence && <pre style={{ marginTop: 6, fontSize: 11, overflowX: "auto", maxHeight: 120 }}>{jkEvidence}</pre>}
        </section>
      )}

      {(glStatus?.connected || azStatus?.connected) && (
        <section aria-label="GitLab and Azure Pipelines CI execution" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>GitLab & Azure Pipelines CI (M52)</strong>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              {glStatus?.connected && (
                <button
                  type="button"
                  className="mv-btn-ghost"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    try {
                      const p = await post<{ proposal_id: string }>(`${base}/projects/${projectId}/gitlab/proposals`, {});
                      setGlProposal({ proposal_id: p.proposal_id, status: "PROPOSED" });
                      await post(`${base}/projects/${projectId}/gitlab/proposals/${p.proposal_id}/approve`, {});
                      const ex = await post<{ provider_evidence?: { build_id?: string }; state?: string }>(
                        `${base}/projects/${projectId}/gitlab/proposals/${p.proposal_id}/execute`,
                        { operation_id: `op_gl_${Date.now()}` },
                      );
                      setGlProposal({ proposal_id: p.proposal_id, status: ex.state ?? "EXECUTED" });
                      setGlResult(`GitLab pipeline #${ex.provider_evidence?.build_id ?? "?"}: ${ex.state ?? "EXECUTED"}`);
                    } catch (e) {
                      setErr(e instanceof Error ? e.message : "GitLab CI run failed");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Run approved GitLab pipeline
                </button>
              )}
              {azStatus?.connected && (
                <button
                  type="button"
                  className="mv-btn-ghost"
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    try {
                      const p = await post<{ proposal_id: string }>(`${base}/projects/${projectId}/azure-devops/proposals`, {});
                      setAzProposal({ proposal_id: p.proposal_id, status: "PROPOSED" });
                      await post(`${base}/projects/${projectId}/azure-devops/proposals/${p.proposal_id}/approve`, {});
                      const ex = await post<{ provider_evidence?: { build_id?: string }; state?: string }>(
                        `${base}/projects/${projectId}/azure-devops/proposals/${p.proposal_id}/execute`,
                        { operation_id: `op_az_${Date.now()}` },
                      );
                      setAzProposal({ proposal_id: p.proposal_id, status: ex.state ?? "EXECUTED" });
                      setAzResult(`Azure build #${ex.provider_evidence?.build_id ?? "?"}: ${ex.state ?? "EXECUTED"}`);
                    } catch (e) {
                      setErr(e instanceof Error ? e.message : "Azure pipeline run failed");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  Run approved Azure pipeline
                </button>
              )}
            </div>
          </div>
          {(glResult || glProposal) && <div style={{ fontSize: 11, marginTop: 4 }}>{glResult || `GitLab proposal ${glProposal?.proposal_id} (${glProposal?.status})`}</div>}
          {(azResult || azProposal) && <div style={{ fontSize: 11, marginTop: 4 }}>{azResult || `Azure proposal ${azProposal?.proposal_id} (${azProposal?.status})`}</div>}
        </section>
      )}

      {cntStatus?.connected && (
        <section aria-label="Containers Docker Podman execution" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>
              Containers ({cntStatus.runtime?.runtime_kind ?? "docker"} · {cntStatus.runtime?.version ?? "ready"}) (M53)
            </strong>
            <button
              type="button"
              className="mv-btn-ghost"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  const p = await post<{ proposal_id: string }>(`${base}/projects/${projectId}/containers/proposals`, {});
                  await post(`${base}/projects/${projectId}/containers/proposals/${p.proposal_id}/approve`, {});
                  const ex = await post<{ image_tag: string; digest?: string; state: string }>(
                    `${base}/projects/${projectId}/containers/proposals/${p.proposal_id}/execute`,
                    { operation_id: `op_cnt_${Date.now()}` },
                  );
                  setCntResult(`Built ${ex.image_tag} (${(ex.digest ?? "").slice(0, 19)}): ${ex.state}`);
                } catch (e) {
                  setErr(e instanceof Error ? e.message : "Container build failed");
                } finally {
                  setBusy(false);
                }
              }}
            >
              Build & verify container image
            </button>
          </div>
          {cntResult && <div style={{ fontSize: 11, marginTop: 4 }}>{cntResult}</div>}
        </section>
      )}

      {toolReady && (
        <section aria-label="Tool readiness and governed installation" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>
              Environment Tools (M54) · Device: {toolReady.device_authorized ? toolReady.authorized_device_id : "No authorized Local Agent"}
            </strong>
            {toolReady.device_authorized && (
              <button
                type="button"
                className="mv-btn-ghost"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const p = await post<{ proposal_id: string }>(`${base}/projects/${projectId}/tools/proposals`, {
                      tool_id: "opentofu",
                      exact_version: "1.8.8",
                      strategy: "PORTABLE_BINARY",
                    });
                    await post(`${base}/projects/${projectId}/tools/proposals/${p.proposal_id}/approve`, {});
                    const ex = await post<{ tool_id: string; observed_version?: string; state: string }>(
                      `${base}/projects/${projectId}/tools/proposals/${p.proposal_id}/execute`,
                      { operation_id: `op_tl_${Date.now()}` },
                    );
                    setToolResult(`Installed ${ex.tool_id} (${ex.observed_version ?? "verified"}): ${ex.state}`);
                  } catch (e) {
                    setErr(e instanceof Error ? e.message : "Tool installation failed");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Install approved OpenTofu CLI
              </button>
            )}
          </div>
          <div style={{ fontSize: 11, marginTop: 4 }}>
            {toolReady.assessments.map((a) => `${a.tool_id}:${a.status}`).join(" · ")}
          </div>
          {toolResult && <div style={{ fontSize: 11, marginTop: 4 }}>{toolResult}</div>}
        </section>
      )}

      {sshStatus?.connected && sshStatus.active_connection && (
        <section aria-label="SSH remote engineering" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>
              SSH Remote ({sshStatus.active_connection.username}@{sshStatus.active_connection.host}) (M55)
            </strong>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
              <button
                type="button"
                className="mv-btn-ghost"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    const p = await post<{ proposal_id: string }>(`${base}/projects/${projectId}/ssh/proposals`, {
                      operation_id: "ssh.file.write",
                      args: { path: "deployed.txt", content: "m55-verified\n" },
                    });
                    await post(`${base}/projects/${projectId}/ssh/proposals/${p.proposal_id}/approve`, {});
                    const ex = await post<{ ssh_operation_id: string; verified_sha256?: string; state: string }>(
                      `${base}/projects/${projectId}/ssh/proposals/${p.proposal_id}/execute`,
                      { operation_id: `op_ssh_${Date.now()}` },
                    );
                    setSshResult(`SSH ${ex.ssh_operation_id} (${(ex.verified_sha256 ?? "").slice(0, 12)}): ${ex.state}`);
                  } catch (e) {
                    setErr(e instanceof Error ? e.message : "SSH operation failed");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Run approved remote SSH update
              </button>
            </div>
          </div>
          <div style={{ fontSize: 11, marginTop: 4 }}>
            Pinned host key: {sshStatus.active_connection.host_identity?.fingerprint_sha256 ?? "pinned"}
          </div>
          {sshResult && <div style={{ fontSize: 11, marginTop: 4 }}>{sshResult}</div>}
        </section>
      )}

      {iacStatus?.ready && (
        <section aria-label="IaC and configuration management" className="mv-card" style={{ padding: "12px 14px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 13 }}>
              IaC ({iacStatus.engine} · serial {iacStatus.state?.serial ?? 1}) (M56)
            </strong>
            <button
              type="button"
              className="mv-btn-ghost"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  const p = await post<{ proposal_id: string; plan_summary: { create_count: number; saved_plan_sha256: string } }>(
                    `${base}/projects/${projectId}/iac/plan`,
                    { engine: "opentofu", create_count: 2 },
                  );
                  await post(`${base}/projects/${projectId}/iac/proposals/${p.proposal_id}/approve`, {});
                  const ex = await post<{ state: string; resulting_state?: { serial: number; resource_count: number } }>(
                    `${base}/projects/${projectId}/iac/proposals/${p.proposal_id}/execute`,
                    { operation_id: `op_iac_${Date.now()}` },
                  );
                  setIacResult(
                    `Applied ${p.plan_summary.saved_plan_sha256.slice(0, 12)} (+${p.plan_summary.create_count}) -> serial ${ex.resulting_state?.serial ?? "?"}: ${ex.state}`,
                  );
                } catch (e) {
                  setErr(e instanceof Error ? e.message : "IaC operation failed");
                } finally {
                  setBusy(false);
                }
              }}
            >
              Plan, approve & apply OpenTofu
            </button>
          </div>
          {iacResult && <div style={{ fontSize: 11, marginTop: 4 }}>{iacResult}</div>}
        </section>
      )}

      <details open>
        <summary style={{ cursor: "pointer", fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
          Engineering stage details (Requirements, Architecture, Pipeline, Compatibility, Artifacts, Cost)
        </summary>
        <RequirementsPanel key={projectId + "-reqs"} base={base} projectId={projectId} conversationId={conversationId} owner={owner} />
        <ArchitecturePanel key={projectId + "-arch"} base={base} projectId={projectId} owner={owner} />
        <PipelinePanel key={projectId + "-pipe"} base={base} projectId={projectId} owner={owner} />
        <EvaluationPanel key={projectId + "-eval"} base={base} projectId={projectId} owner={owner} />
        <ArtifactPanel key={projectId + "-art"} base={base} projectId={projectId} owner={owner} />
        <CostPanel key={projectId + "-cost"} base={base} projectId={projectId} owner={owner} />
      </details>
    </div>
  );
}
