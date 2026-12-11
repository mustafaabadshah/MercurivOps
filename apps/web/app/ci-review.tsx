"use client";

import { FormEvent, useEffect, useState } from "react";

export type PlanStep = { id: string; title: string; depends_on: string[] };
export type SandboxCheck = { check: string; passed: boolean; exit_code: number; output: string };
export type SecurityFinding = { severity: string; category: string; path: string; line: number; message: string };
export type PlanResultItem = {
  step: string;
  indexed_files?: number;
  workflows?: string[];
  workflow_evidence?: string[];
  manifests?: string[];
  proposed_files?: Record<string, string>;
  sandbox?: { isolated: boolean; env_scrubbed: boolean; verdict: string; checks: SandboxCheck[] };
  findings?: SecurityFinding[];
  summary?: { total: number; high: number; medium: number; low: number };
  verdict?: string;
  finding?: string;
  coverage?: string;
};
type PrResult = { branch: string; pr_number: number; pr_url: string; head_sha: string };
export type EngineeringPlan = {
  plan_id: string;
  objective: string;
  policy_version?: string;
  base_commit: string;
  index_epoch: number;
  digest: string;
  status: "draft" | "approved" | "completed" | "cancelled";
  next_step: number;
  expires_at: number | null;
  steps: PlanStep[];
  results: PlanResultItem[];
};

type Props = {
  base: string;
  repository: string;
  commit: string | null;
  indexEpoch: number;
  objectiveHint?: string;
  stale: boolean;
  owner: boolean;
  request: <T>(path: string, body?: object) => Promise<T>;
};

export default function CiReview({
  base,
  repository,
  commit,
  indexEpoch,
  objectiveHint,
  stale,
  owner,
  request,
}: Props) {
  const [plans, setPlans] = useState<EngineeringPlan[]>([]);
  const [notice, setNotice] = useState("");
  const [isError, setIsError] = useState(false);
  const [working, setWorking] = useState(false);
  const [objective, setObjective] = useState("");
  const [planType, setPlanType] = useState<
    "ci_review" | "readiness_audit" | "ci_generate" | "security_audit" | "gitops_deploy" | "ci_autofix" | "iac_review" | "k8s_remediate"
  >("ci_review");
  const [publishedPrs, setPublishedPrs] = useState<Record<string, PrResult>>({});

  const listPath = `${base}/repositories/${repository}/plans`;

  useEffect(() => {
    let active = true;
    request<EngineeringPlan[]>(listPath)
      .then(rows => {
        if (active) setPlans(rows);
      })
      .catch(error => {
        if (active) {
          setIsError(true);
          setNotice(error instanceof Error ? error.message : "Failed to load plans.");
        }
      });
    return () => { active = false; };
  }, [listPath, request]);

  async function mutate(path: string, body: object) {
    setWorking(true);
    setNotice("");
    setIsError(false);
    try {
      const plan = await request<EngineeringPlan>(path, body);
      setPlans(rows => [plan, ...rows.filter(row => row.plan_id !== plan.plan_id)]);
      return true;
    } catch (error) {
      setIsError(true);
      setNotice(error instanceof Error ? error.message : "Plan request failed.");
      return false;
    } finally {
      setWorking(false);
    }
  }

  async function draftPlan(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!objective.trim()) return;
    if (await mutate(`${base}/plans`, {
      repository_id: repository,
      objective: objective.trim(),
      plan_type: planType,
    })) {
      setObjective("");
    }
  }

  function statusTone(status: EngineeringPlan["status"]) {
    if (status === "completed") return "success";
    if (status === "approved") return "accent";
    return "warn";
  }

  return (
    <div className="stack">
      <div className="card">
        <div className="card-header">
          <div>
            <h2>Governed Execution Plans</h2>
            <p className="muted">
              Draft an immutable, SHA-256 digested plan bound to the current repository commit and index epoch.
            </p>
          </div>
          {commit && <span className="pill">commit {commit.slice(0, 8)} · epoch {indexEpoch}</span>}
        </div>

        {(stale || !commit) && (
          <div className="banner error">
            Refresh the repository index before drafting or advancing a plan.
          </div>
        )}
        {notice && (
          <div className={`banner ${isError ? "error" : ""}`} role="status">
            {notice}
          </div>
        )}

        {owner && (
          <form onSubmit={draftPlan} className="stack">
            <div className="grid-2">
              <div className="field">
                <label htmlFor="plan-type">Plan Template</label>
                <select
                  id="plan-type"
                  value={planType}
                  disabled={working}
                  onChange={e => setPlanType(e.target.value as typeof planType)}
                >
                  <option value="ci_review">CI/CD Workflow Review (2 steps)</option>
                  <option value="ci_autofix">CI/CD Failure Triage &amp; Auto-Fix PR (3 steps)</option>
                  <option value="ci_generate">Generate &amp; Sandbox-Validate CI Workflow (3 steps)</option>
                  <option value="iac_review">IaC Plan Risk &amp; Drift Review (2 steps)</option>
                  <option value="k8s_remediate">Kubernetes GitOps Remediation PR (3 steps)</option>
                  <option value="gitops_deploy">Generate GitOps K8s &amp; OpenTofu PR (3 steps)</option>
                  <option value="readiness_audit">Production Readiness Audit (3 steps)</option>
                  <option value="security_audit">DevSecOps Security Audit (2 steps)</option>
                </select>
              </div>
              <div className="field">
                <label htmlFor="plan-objective">Objective</label>
                <input
                  id="plan-objective"
                  name="objective"
                  maxLength={1000}
                  required
                  value={objective}
                  onChange={event => setObjective(event.target.value)}
                  placeholder="Verify CI coverage and deployment readiness"
                />
              </div>
            </div>
            <div className="row">
              <button className="primary" disabled={working || stale || !commit}>
                {working ? "Drafting…" : "Draft governed plan"}
              </button>
              {objectiveHint && (
                <button
                  type="button"
                  disabled={working}
                  onClick={() => setObjective(objectiveHint.slice(0, 1000))}
                >
                  Use latest chat prompt
                </button>
              )}
            </div>
          </form>
        )}
      </div>

      {plans.length === 0 ? (
        <div className="card">
          <p className="muted">No execution plans drafted for this repository yet.</p>
        </div>
      ) : (
        plans.map(plan => {
          const expired = !!plan.expires_at && plan.expires_at * 1000 <= Date.now();
          const changed = stale || plan.base_commit !== commit || plan.index_epoch !== indexEpoch;
          const target = `${base}/plans/${plan.plan_id}`;
          return (
            <article key={plan.plan_id} className="card">
              <div className="card-header">
                <div>
                  <h3>{plan.objective}</h3>
                  <p className="muted" style={{ marginTop: 4 }}>
                    {plan.policy_version || "ci-review-1"} · commit <code>{plan.base_commit.slice(0, 8)}</code> · epoch {plan.index_epoch}
                  </p>
                </div>
                <span className={`pill ${statusTone(plan.status)}`}>{plan.status === "cancelled" ? "Local plan cancelled" : plan.status}</span>
              </div>

              {(plan.status === "draft" || plan.status === "approved") && (expired || changed) && (
                <div className="banner error">
                  {expired ? "Approval expired (15m TTL)." : "Repository snapshot changed."} Draft a fresh plan to continue.
                </div>
              )}

              <ol className="step-list">
                {plan.steps.map((step, index) => {
                  const done = index < plan.next_step;
                  const active = plan.status === "approved" && index === plan.next_step;
                  return (
                    <li key={step.id} className="step-item">
                      <span>
                        <strong>{index + 1}. {step.title}</strong>
                        {step.depends_on.length > 0 && (
                          <span className="muted"> · depends on {step.depends_on.join(", ")}</span>
                        )}
                      </span>
                      <span className={`pill ${done ? "success" : active ? "accent" : ""}`}>
                        {done ? "completed" : plan.status === "cancelled" ? "cancelled" : active ? "ready" : "pending"}
                      </span>
                    </li>
                  );
                })}
              </ol>

              {plan.results.length > 0 && (
                <div className="stack" style={{ marginBottom: 14 }}>
                  {plan.results.map(result => (
                    <div key={result.step} className="card" style={{ background: "var(--bg)", padding: 12 }}>
                      <div className="row" style={{ justifyContent: "space-between", marginBottom: 6 }}>
                        <strong>Step: {result.step}</strong>
                        {result.verdict && (
                          <span className={`pill ${result.verdict === "PASS" ? "success" : "warn"}`}>
                            {result.verdict}
                          </span>
                        )}
                      </div>
                      {result.indexed_files !== undefined && (
                        <p className="muted">{result.indexed_files} indexed files ({result.coverage || "bounded"})</p>
                      )}
                      {result.finding && <p style={{ margin: "6px 0" }}>{result.finding}</p>}
                      {(result.workflows || result.workflow_evidence || []).length > 0 && (
                        <div className="evidence-bar">
                          {(result.workflows || result.workflow_evidence || []).map(path => (
                            <span key={path} className="evidence-chip">{path}</span>
                          ))}
                        </div>
                      )}
                      {result.proposed_files && Object.entries(result.proposed_files).map(([filePath, content]) => (
                        <details key={filePath} style={{ marginTop: 8 }}>
                          <summary className="muted" style={{ cursor: "pointer", fontSize: 12.5 }}>
                            Proposed file: <code>{filePath}</code>
                          </summary>
                          <pre style={{ marginTop: 8, padding: 10, borderRadius: 8, background: "var(--surface)", border: "1px solid var(--border)", overflowX: "auto" }}>
                            {content}
                          </pre>
                        </details>
                      ))}
                      {result.sandbox && (
                        <div className="stack" style={{ marginTop: 8 }}>
                          {result.sandbox.checks.map(chk => (
                            <div key={chk.check} className="step-item">
                              <span><code>{chk.check}</code> — {chk.output}</span>
                              <span className={`pill ${chk.passed ? "success" : "danger"}`}>
                                {chk.passed ? "PASS" : "FAIL"}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                      {result.findings && result.findings.length > 0 && (
                        <div className="stack" style={{ marginTop: 8 }}>
                          {result.findings.map((f, idx) => (
                            <div key={`${f.path}-${f.line}-${idx}`} className="step-item">
                              <span>
                                <code>{f.path}:{f.line}</code> — {f.message}
                              </span>
                              <span className={`pill ${f.severity === "HIGH" ? "danger" : f.severity === "MEDIUM" ? "warn" : ""}`}>
                                {f.severity}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              <div className="row" style={{ justifyContent: "space-between" }}>
                <details>
                  <summary className="muted" style={{ cursor: "pointer", fontSize: 12.5 }}>
                    SHA-256 Digest
                  </summary>
                  <code style={{ display: "inline-block", marginTop: 6 }}>{plan.digest}</code>
                </details>
                <div className="row">
                  {owner && (plan.status === "draft" || plan.status === "approved") && (
                    <button disabled={working} onClick={() => void mutate(target + "/cancel", {})}>Cancel local plan</button>
                  )}
                  {owner && plan.status === "draft" && (
                    <button
                      className="primary"
                      disabled={working || changed}
                      onClick={() => void mutate(target + "/approve", { digest: plan.digest })}
                    >
                      Approve plan
                    </button>
                  )}
                  {owner && plan.status === "approved" && (
                    <button
                      className="primary"
                      disabled={working || changed || expired}
                      onClick={() => void mutate(target + "/advance", { digest: plan.digest, position: plan.next_step })}
                    >
                      Run step {plan.next_step + 1}
                    </button>
                  )}
                  {owner && plan.status === "completed" && plan.results.some(r => r.proposed_files) && !publishedPrs[plan.plan_id] && (
                    <button
                      className="primary"
                      disabled={working || changed || expired}
                      onClick={async () => {
                        setWorking(true);
                        setNotice("");
                        setIsError(false);
                        try {
                          const pr = await request<PrResult>(target + "/publish-pr", { digest: plan.digest });
                          setPublishedPrs(prev => ({ ...prev, [plan.plan_id]: pr }));
                          setNotice(`Pull request #${pr.pr_number} opened on ${pr.branch}.`);
                        } catch (error) {
                          setIsError(true);
                          setNotice(error instanceof Error ? error.message : "PR creation failed.");
                        } finally {
                          setWorking(false);
                        }
                      }}
                    >
                      Publish PR
                    </button>
                  )}
                  {publishedPrs[plan.plan_id] && (
                    <a
                      className="pill success"
                      href={publishedPrs[plan.plan_id].pr_url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      PR #{publishedPrs[plan.plan_id].pr_number} opened
                    </a>
                  )}
                </div>
              </div>
            </article>
          );
        })
      )}
    </div>
  );
}
