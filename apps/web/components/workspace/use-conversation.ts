"use client";

import { useEffect, useRef, useState } from "react";
import { ApiError, ChatMeta, ChatVerification, LocalDirectoryGrantRequired } from "../../lib/client";
import { Conversation, Context, Evidence, failureMessage, generalContext, load, Message, post, Project, put } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";
import { ConversationWorkflowItem, listConversationWorkflows } from "../../lib/workflow-api";
import type { Activity, BudgetInterrupt, MessagePage, PlanSummary, ResumeResult, RunEvent, RunSnapshot } from "./conversation-types";
import { activityFromEvent, budgetInterruptFromPayload, buildManagedInterrupt, mergePlanSummary, planFromPayload, plainText } from "./conversation-helpers";

export function useConversation(base: string, onProject: (project: Project) => void, userId?: string) {
  const scope = userId || "anonymous";
  const storageKey = (name: string, id: string) => `mercurivops-${name}:${scope}:${base}:${id}`;
  const readSaved = (name: string, id: string) => localStorage.getItem(storageKey(name, id)) ?? "";
  const writeSaved = (name: string, id: string, value: string) => localStorage.setItem(storageKey(name, id), value);
  const readExcluded = (id: string) => {
    try {
      const savedTools = JSON.parse(localStorage.getItem(storageKey("tools-excluded", id)) ?? "[]");
      return Array.isArray(savedTools) ? savedTools.filter((item): item is string => typeof item === "string") : [];
    } catch { return []; }
  };

  const [recent, setRecent] = useState<Conversation[]>([]);
  const [active, setActive] = useState<string | null>(null);
  const [navigationVersion, setNavigationVersion] = useState(0);
  const [legacy, setLegacy] = useState(true);
  const [context, setContext] = useState<Context>(generalContext);
  const [awsConnection, setAwsConnection] = useState("");
  const [azureConnection, setAzureConnection] = useState("");
  const [gcpConnection, setGcpConnection] = useState("");
  const [kubeConnection, setKubeConnection] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [messageCursor, setMessageCursor] = useState<number | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [answer, setAnswer] = useState("");
  const [pendingQuestion, setPendingQuestion] = useState("");
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [activity, setActivity] = useState<Activity[]>([]);
  const [model, setModel] = useState("");
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState("");
  const [activeRun, setActiveRun] = useState("");
  const [cancelRequested, setCancelRequested] = useState(false);
  const [workflowHistory, setWorkflowHistory] = useState<ConversationWorkflowItem[]>([]);
  const [historyRefreshVersion, setHistoryRefreshVersion] = useState(0);
  const [managedInterrupt, setManagedInterrupt] = useState<{
    thread_id: string;
    payload: {
      requirement: string; provider_id: string; toolkit: string; authorize_url?: string; attempt_id?: string;
      message: string; repository_name?: string; resource_id?: string; connection_id?: string;
    };
  } | null>(null);
  const [managedAuthStatus, setManagedAuthStatus] = useState<{
    status: string;
    connection_id?: string | null;
    grant_ready: boolean;
    can_auto_resume: boolean;
  } | null>(null);
  const [budgetInterrupt, setBudgetInterrupt] = useState<BudgetInterrupt | null>(null);
  const [resumePhase, setResumePhase] = useState("");
  const [verification, setVerification] = useState<ChatVerification | null>(null);
  const [workflowResults, setWorkflowResults] = useState<Record<string, unknown>[]>([]);
  const [plans, setPlans] = useState<PlanSummary[]>([]);
  const [provenance, setProvenance] = useState<Record<string, unknown> | null>(null);
  const [modelResolution, setModelResolution] = useState<Record<string, unknown> | null>(null);
  const [modelMode, setModelMode] = useState("");
  const [runtimeEngine, setRuntimeEngine] = useState("");
  const [delegations, setDelegations] = useState<unknown[]>([]);
  const [reGroundingApplied, setReGroundingApplied] = useState(false);
  const [localDirectoryGrantRequired, setLocalDirectoryGrantRequired] = useState<LocalDirectoryGrantRequired | null>(null);
  const [structuredError, setStructuredError] = useState<{ state?: string; reason?: string; details?: unknown } | null>(null);
  const [recoveredRunId, setRecoveredRunId] = useState("");
  const [wasRecovered, setWasRecovered] = useState(false);
  const [savedRunStatus, setSavedRunStatus] = useState("");
  const [progressRefresh, setProgressRefresh] = useState<"idle" | "loading" | "loaded" | "error">("idle");
  const progressTarget = useRef({ active, recoveredRunId, busy });
  progressTarget.current = { active, recoveredRunId, busy };
  const runConversation = useRef("");
  const recoveredCheckKey = useRef("");
  const [hydrated, setHydrated] = useState(false);
  const stream = useRef<AbortController | null>(null);
  const earlierRequest = useRef<AbortController | null>(null);
  const activeTitle = useRef("");
  const repositoryId = context.repository_id;
  const projectId = context.project_id;
  const transcriptPath = (id: string) => base + "/conversations/" + encodeURIComponent(id) + "/messages";
  const autoResumedAttempt = useRef("");
  useEffect(() => () => stream.current?.abort(), []);

  function applyResultMeta(result: Record<string, unknown>, appendActivity = false) {
    if (typeof result.runtime_engine === "string" && result.runtime_engine) setRuntimeEngine(result.runtime_engine);
    if (typeof result.model_mode === "string" && result.model_mode) setModelMode(result.model_mode);
    if (result.model_resolution && typeof result.model_resolution === "object" && !Array.isArray(result.model_resolution)) {
      setModelResolution(result.model_resolution as Record<string, unknown>);
    }
    if (typeof result.verification_status === "string" && result.verification_status !== "NOT_APPLICABLE") {
      setVerification({
        status: result.verification_status,
        reasons: Array.isArray(result.verification_reasons) ? result.verification_reasons.map(String) : [],
        checks: Array.isArray(result.verification_checks) ? result.verification_checks : [],
        unverified_claims: Array.isArray(result.unverified_claims) ? result.unverified_claims.map(String) : [],
      });
    }
    if (Array.isArray(result.workflow_results) && result.workflow_results.length) {
      setWorkflowResults(previous => {
        const incoming = result.workflow_results as Record<string, unknown>[];
        if (incoming.length === 1 && typeof incoming[0]?.workflow_id === "string") {
          const wfId = incoming[0].workflow_id as string;
          if (previous.some(item => item.workflow_id === wfId)) {
            return previous.map(item => item.workflow_id === wfId ? incoming[0] : item);
          }
        }
        return incoming;
      });
    }
    if (Array.isArray(result.drafted_plans) && result.drafted_plans.length) {
      const incomingPlans = (result.drafted_plans as Record<string, unknown>[])
        .filter(item => item && typeof item === "object")
        .map(planFromPayload);
      setPlans(previous => {
        const next = [...previous];
        for (const plan of incomingPlans) {
          const idx = plan.plan_id ? next.findIndex(item => item.plan_id === plan.plan_id) : -1;
          if (idx >= 0) next[idx] = mergePlanSummary(next[idx], plan);
          else next.push(plan);
        }
        return next.slice(-20);
      });
    }
    if (Array.isArray(result.delegation_records) && result.delegation_records.length) setDelegations(result.delegation_records);
    else if (Array.isArray(result.delegations)) setDelegations(result.delegations);
    if (result.provenance && typeof result.provenance === "object" && !Array.isArray(result.provenance)) {
      setProvenance(result.provenance as Record<string, unknown>);
    }
    if (result.re_grounding_applied === true) {
      setReGroundingApplied(true);
      if (appendActivity) {
        setActivity(items => items.some(item => item.kind === "re-grounding") ? items : [
          ...items, { kind: "re-grounding", text: "Repository evidence changed — prior claims marked stale and re-grounded." },
        ]);
      }
    }
  }

  function upsertPlan(plan: PlanSummary) {
    if (!plan.plan_id && !plan.digest && !plan.workflow_id) return;
    setPlans(previous => {
      const next = [...previous];
      const key = plan.plan_id || plan.workflow_id || plan.digest;
      const idx = key ? next.findIndex(item => (item.plan_id || item.workflow_id || item.digest) === key) : -1;
      if (idx >= 0) next[idx] = mergePlanSummary(next[idx], plan);
      else next.push(plan);
      return next.slice(-20);
    });
  }

  function applyMetaEvent(meta: ChatMeta & { type: "meta" }) {
    if (meta.provider || meta.model) {
      const local = meta.provider === "local" || meta.modelMode === "local_evidence";
      setModel(local ? `Local evidence · deterministic${meta.model ? " · " + meta.model : ""}`
        : [meta.provider, meta.model].filter(Boolean).join(" · "));
    }
    if (meta.modelMode) setModelMode(meta.modelMode);
    else if (meta.provider === "local") setModelMode("local_evidence");
    if (meta.runtimeEngine) setRuntimeEngine(meta.runtimeEngine);
    if (meta.runId) setRecoveredRunId(meta.runId);
    setLocalDirectoryGrantRequired(meta.localDirectoryGrantRequired ?? null);
    applyResultMeta({
      verification_status: meta.verificationStatus,
      verification_reasons: meta.verificationReasons,
      verification_checks: meta.verificationChecks,
      unverified_claims: meta.unverifiedClaims,
      workflow_results: meta.workflowResults,
      drafted_plans: meta.draftedPlans,
      delegations: meta.delegations,
      delegation_records: meta.delegationRecords,
      provenance: meta.provenance,
      model_resolution: meta.modelResolution,
      re_grounding_applied: meta.reGroundingApplied,
    }, true);
  }

  function applySnapshot(snapshot: RunSnapshot, mode: "replace" | "append") {
    setSavedRunStatus(snapshot.status);
    const events = Array.isArray(snapshot.events) ? snapshot.events : [];
    const built: Activity[] = [];
    for (const item of events) {
      const act = activityFromEvent(item.type, item.payload || {});
      if (!act) continue;
      if (act.callId && built.some(existing => existing.kind === act.kind && existing.callId === act.callId)) {
        const idx = built.findIndex(existing => existing.kind === act.kind && existing.callId === act.callId);
        built[idx] = act;
      } else {
        built.push(act);
      }
    }
    const result = snapshot.result && typeof snapshot.result === "object" ? snapshot.result : {};
    const eventPlans: PlanSummary[] = [];
    for (const item of events) {
      if (!["plan_created", "plan_updated", "plan_approval_required"].includes(item.type)) continue;
      const plan = planFromPayload(item.payload || {});
      if (item.type === "plan_approval_required" && (!plan.status || plan.status === "APPROVAL_REQUIRED_AT_CREATION")) plan.status = "APPROVAL_REQUESTED";
      if (!plan.plan_id && !plan.digest && !plan.workflow_id) continue;
      const idx = eventPlans.findIndex(existing => (existing.plan_id || existing.workflow_id || existing.digest) === (plan.plan_id || plan.workflow_id || plan.digest));
      if (idx >= 0) eventPlans[idx] = mergePlanSummary(eventPlans[idx], plan);
      else eventPlans.push(plan);
    }
    if (mode === "replace") {
      if (eventPlans.length) setPlans(eventPlans.slice(-20));
      if (!built.some(item => item.kind === "tool") && Array.isArray(snapshot.tool_calls)) {
        for (const call of snapshot.tool_calls.slice(0, 40)) {
          if (!call || typeof call !== "object") continue;
          const name = String((call as Record<string, unknown>).tool_name || (call as Record<string, unknown>).name || "tool").replaceAll("_", " ");
          built.push({ kind: "tool", text: `Recorded tool outcome: ${name}` });
        }
      }
      if (typeof result.re_grounding_applied === "boolean" ? result.re_grounding_applied : snapshot.re_grounding_applied) {
        built.push({ kind: "re-grounding", text: "Repository evidence changed — prior claims marked stale and re-grounded." });
      }
      setActivity(built.slice(-100));
      const snapshotBudget = budgetInterruptFromPayload(result.interrupt_payload);
      if (snapshotBudget) setBudgetInterrupt(snapshotBudget);
      else if (["COMPLETED", "FAILED", "CANCELLED"].includes(snapshot.status)) setBudgetInterrupt(null);
    } else if (built.length) {
      setActivity(items => {
        const next = [...items];
        for (const act of built) {
          const dup = act.callId ? next.findIndex(existing => existing.kind === act.kind && existing.callId === act.callId) : -1;
          if (dup >= 0) next[dup] = act; else next.push(act);
        }
        return next.slice(-100);
      });
    }
    applyResultMeta({
      runtime_engine: snapshot.runtime_engine ?? result.runtime_engine,
      model_mode: snapshot.model_mode ?? result.model_mode,
      model_resolution: snapshot.model_resolution ?? result.model_resolution,
      verification_status: snapshot.verification_status ?? result.verification_status,
      verification_reasons: snapshot.verification_reasons ?? result.verification_reasons,
      verification_checks: snapshot.verification_checks ?? result.verification_checks,
      unverified_claims: snapshot.unverified_claims ?? result.unverified_claims,
      workflow_results: (snapshot.workflow_results && snapshot.workflow_results.length ? snapshot.workflow_results : result.workflow_results),
      drafted_plans: Array.isArray(snapshot.drafted_plans) && snapshot.drafted_plans.length ? snapshot.drafted_plans : result.drafted_plans,
      delegations: snapshot.delegations && snapshot.delegations.length ? snapshot.delegations : result.delegations,
      delegation_records: snapshot.delegation_records ?? result.delegation_records,
      provenance: snapshot.provenance ?? result.provenance,
      re_grounding_applied: result.re_grounding_applied ?? snapshot.re_grounding_applied,
    }, false);
    if (snapshot.model_mode === "local_evidence") setModel("Local evidence · deterministic");
    if (snapshot.status === "INTERRUPTED" && snapshot.thread_id) {
      const payload = result.interrupt_payload && typeof result.interrupt_payload === "object"
        ? result.interrupt_payload as Record<string, unknown> : undefined;
      const budget = budgetInterruptFromPayload(payload);
      if (budget) setBudgetInterrupt(budget);
      const builtInterrupt = buildManagedInterrupt(snapshot.thread_id, payload);
      if (builtInterrupt) {
        setManagedInterrupt(builtInterrupt);
        setResumePhase("waiting_for_authorization");
      }
    }
  }

  useEffect(() => {
    const attemptId = managedInterrupt?.payload?.attempt_id;
    if (!active || !managedInterrupt || !attemptId || busy) return;
    const aid = attemptId;
    if (autoResumedAttempt.current === aid) return;
    let cancelled = false;
    let checks = 0;

    async function checkAttempt() {
      if (cancelled || autoResumedAttempt.current === aid) return;
      checks += 1;
      try {
        const res = await load<{
          status: string;
          connection_id?: string | null;
          grant_ready: boolean;
          can_auto_resume: boolean;
        }>(`${base}/managed-integrations/attempts/${encodeURIComponent(aid)}/status`);
        if (cancelled) return;
        setManagedAuthStatus(res);
        if (res.status === "connected" && !res.grant_ready) setResumePhase("repository_grant_required");
        else if (res.can_auto_resume && res.connection_id) setResumePhase("resuming");
        else if (res.status === "cancelled" || res.status === "expired") setResumePhase("cancelled_or_expired");
        else if (res.status) setResumePhase(String(res.status));
        if (res.status === "cancelled" || res.status === "expired") {
          autoResumedAttempt.current = aid;
          return;
        }
        if (res.can_auto_resume && res.connection_id) {
          autoResumedAttempt.current = aid;
          await resumeManaged(res.connection_id);
        }
      } catch {
        // Manual Continue investigation remains available as recovery fallback.
      }
    }

    const onFocus = () => { void checkAttempt(); };
    window.addEventListener("focus", onFocus);
    const timer = window.setInterval(() => {
      if (checks >= 90) {
        window.clearInterval(timer);
        return;
      }
      void checkAttempt();
    }, 2000);
    void checkAttempt();

    return () => {
      cancelled = true;
      window.removeEventListener("focus", onFocus);
      window.clearInterval(timer);
    };
  }, [active, base, busy, managedInterrupt]);

  useEffect(() => {
    let current = true;
    load<Conversation[]>(base + "/conversations").then(async items => {
      if (!current) return;
      setRecent(items);
      const id = new URLSearchParams(window.location.search).get("conversation");
      const saved = id ? items.find(item => item.id === id) ??
        await load<Conversation>(base + "/conversations/" + encodeURIComponent(id)) : undefined;
      if (!current) return;
      if (saved) {
        activeTitle.current = saved.title;
        setActive(saved.id);
        setContext({
          repository_id: saved.repository_id,
          project_id: saved.project_id,
          account_resource_id: saved.account_resource_id ?? null,
        });
        setAwsConnection(readSaved("aws", saved.id));
        setAzureConnection(readSaved("azure", saved.id));
        setGcpConnection(readSaved("gcp", saved.id));
        setKubeConnection(readSaved("kube", saved.id));
        setExcluded(readExcluded(saved.id));
        setLegacy(false);
      }
    }).catch(error => {
      if (current) setError(failureMessage(error));
    }).finally(() => { if (current) setHydrated(true); });
    return () => { current = false; };
  }, [base]);

  useEffect(() => {
    if (!hydrated) return;
    const controller = new AbortController();
    const query = new URLSearchParams();
    if (repositoryId) query.set("repository_id", repositoryId);
    else if (projectId) query.set("project_id", projectId);
    if (!active && !legacy) return;
    const page = active
      ? load<MessagePage>(transcriptPath(active), controller.signal)
      : load<Message[]>(base + "/chat" + (query.size ? "?" + query : ""), controller.signal)
        .then(items => ({ items, next_cursor: null }));
    page.then(result => {
      if (!controller.signal.aborted) {
        setMessages(result.items);
        setMessageCursor(result.next_cursor);
      }
    }).catch(error => {
      if (!controller.signal.aborted) setError(failureMessage(error));
    }).finally(() => { if (!controller.signal.aborted) setReady(true); });
    return () => {
      controller.abort();
      earlierRequest.current?.abort();
      earlierRequest.current = null;
    };
  }, [base, active, legacy, repositoryId, projectId, hydrated]);

  useEffect(() => {
    if (!active || !ready || busy) return;
    const key = `${base}::${active}`;
    if (recoveredCheckKey.current === key) return;
    recoveredCheckKey.current = key;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;
    async function follow(runId: string, initial: boolean) {
      try {
        const path = base + "/conversations/" + encodeURIComponent(active!) + "/runs/" + encodeURIComponent(runId);
        const snapshot = await load<RunSnapshot>(path + "/events?after=" + (initial ? 0 : cursor));
        if (disposed) return;
        cursor = snapshot.next_sequence;
        if (initial) {
          setRecoveredRunId(runId);
          setWasRecovered(true);
          applySnapshot(snapshot, "replace");
        } else if ((snapshot.events?.length ?? 0) > 0) {
          applySnapshot(snapshot, "append");
        }
        if (snapshot.status === "ACTIVE") {
          setActiveRun(runId); runConversation.current = active!; setCancelRequested(snapshot.cancel_requested);
          timer = setTimeout(() => void follow(runId, false), 1500);
        } else {
          setActiveRun(""); setCancelRequested(false);
          if (snapshot.status === "COMPLETED") {
            try { await post(path + "/recover", {}); } catch {
              // Recovery is idempotent; persisted snapshot/messages remain authoritative.
            }
            const page = await load<MessagePage>(transcriptPath(active!));
            if (!disposed) { setMessages(page.items); setAnswer(""); }
          } else if (snapshot.status === "UNKNOWN") {
            setError("Execution outcome is unresolved. Review saved state before retrying; no work was replayed.");
          } else if (snapshot.status === "CANCELLED") {
            setActivity(items => items.some(item => item.kind === "status" && item.text.startsWith("Run cancelled"))
              ? items : [...items, { kind: "status", text: "Run cancelled. Accepted operations retain their recorded outcomes." }]);
          }
        }
      } catch (error) { if (!disposed) setError(failureMessage(error)); }
    }
    void load<{ id: string; status: string }[]>(base + "/conversations/" + encodeURIComponent(active) + "/runs").then(async runs => {
      if (disposed || !Array.isArray(runs)) return;
      const latest = runs[0];
      if (!latest) return;
      if (["ACTIVE", "INTERRUPTED", "UNKNOWN"].includes(latest.status)) {
        try {
          await post(base + "/conversations/" + encodeURIComponent(active) + "/runs/" + encodeURIComponent(latest.id) + "/recover", {});
        } catch {
          // Development mode and leased runs keep their persisted snapshot; replay below remains available.
        }
      }
      if (!disposed) await follow(latest.id, true);
    }).catch(() => { /* Legacy/development histories may have no durable graph runs. */ });
    return () => { disposed = true; if (timer) clearTimeout(timer); };
  }, [base, active, ready, busy]);

  // WP10-AUD-03: dedicated history-loading effect with cancellation so project-context
  // changes inside an active conversation cleanly reload authoritative workflow history.
  useEffect(() => {
    if (!ready || !active) return;
    let disposed = false;
    const historyController = new AbortController();
    void listConversationWorkflows(base, active, { limit: 50, signal: historyController.signal })
      .then(res => {
        if (!disposed && !historyController.signal.aborted && Array.isArray(res.items)) {
          setWorkflowHistory(res.items);
        }
      })
      .catch(() => { /* Legacy histories may not have durable workflow links yet. */ });
    return () => { disposed = true; historyController.abort(); };
  }, [base, active, ready, context.project_id, context.repository_id, context.account_resource_id, historyRefreshVersion]);

  async function loadEarlier() {
    if (!active || messageCursor === null || earlierRequest.current || busy) return;
    const controller = new AbortController();
    earlierRequest.current = controller;
    setLoadingEarlier(true);
    try {
      const page = await load<MessagePage>(transcriptPath(active) + "?before=" + messageCursor, controller.signal);
      if (!controller.signal.aborted) {
        setMessages(items => [...page.items, ...items]);
        setMessageCursor(page.next_cursor);
      }
    } catch (error) {
      if (!controller.signal.aborted) setError(failureMessage(error));
    } finally {
      if (earlierRequest.current === controller) {
        earlierRequest.current = null;
        setLoadingEarlier(false);
      }
    }
  }

  function remember(id: string | null) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("conversation", id);
    else url.searchParams.delete("conversation");
    window.history.replaceState(null, "", url);
  }

  function clear(next: Context, savedId: string | null, useLegacy: boolean) {
    if (busy) return;
    earlierRequest.current?.abort("conversation-switch");
    earlierRequest.current = null;
    recoveredCheckKey.current = "";
    runConversation.current = "";
    setDraft("");
    setActiveRun(""); setCancelRequested(false);
    setNavigationVersion(version => version + 1);
    setContext(next);
    activeTitle.current = "";
    setAwsConnection(savedId ? readSaved("aws", savedId) : "");
    setAzureConnection(savedId ? readSaved("azure", savedId) : "");
    setGcpConnection(savedId ? readSaved("gcp", savedId) : "");
    setKubeConnection(savedId ? readSaved("kube", savedId) : "");
    setExcluded(savedId ? readExcluded(savedId) : []);
    setActive(savedId);
    setLegacy(useLegacy);
    setMessages([]);
    setMessageCursor(null);
    setLoadingEarlier(false);
    setAnswer("");
    setPendingQuestion("");
    setActivity([]);
    setModel("");
    setEvidence([]);
    setError("");
    setManagedInterrupt(null);
    setBudgetInterrupt(null);
    setManagedAuthStatus(null);
    setResumePhase("");
    setVerification(null);
    setWorkflowResults([]);
    setWorkflowHistory([]);
    setPlans([]);
    setProvenance(null);
    setModelResolution(null);
    setModelMode("");
    setRuntimeEngine("");
    setDelegations([]);
    setReGroundingApplied(false);
    setLocalDirectoryGrantRequired(null);
    setStructuredError(null);
    setRecoveredRunId("");
    setWasRecovered(false);
    setSavedRunStatus("");
    setProgressRefresh("idle");
    setActiveRun("");
    setCancelRequested(false);
    setReady(!savedId && !useLegacy);
    remember(savedId);
  }

  function open(item: Conversation) {
    if (busy) return;
    if (item.id === active) return;
    clear({
      repository_id: item.repository_id,
      project_id: item.project_id,
      account_resource_id: item.account_resource_id ?? null,
    }, item.id, false);
    activeTitle.current = item.title;
  }

  async function updateContext(next: Context) {
    if (busy) return;
    if (!active) {
      earlierRequest.current?.abort();
      earlierRequest.current = null;
      clear(next, null, false);
      return;
    }
    // WP10-AUD-03: persist context update before clearing transient state so a failed PUT
    // preserves visible conversation history instead of leaving an empty view.
    const updated = await put<Conversation>(
      base + "/conversations/" + encodeURIComponent(active) + "/context",
      {
        repository_id: next.repository_id ?? null,
        project_id: next.project_id ?? null,
        account_resource_id: next.account_resource_id ?? null,
      },
    );
    earlierRequest.current?.abort();
    earlierRequest.current = null;
    setWorkflowResults([]);
    setWorkflowHistory([]);
    setPlans([]);
    setEvidence([]);
    setActivity([]);
    setVerification(null);
    setAnswer("");
    setManagedInterrupt(null);
    setBudgetInterrupt(null);
    setManagedAuthStatus(null);
    setDelegations([]);
    setProvenance(null);
    setModelResolution(null);
    setRecoveredRunId("");
    setWasRecovered(false);
    setSavedRunStatus("");
    setProgressRefresh("idle");
    setLocalDirectoryGrantRequired(null);
    setContext({
      repository_id: updated.repository_id,
      project_id: updated.project_id,
      account_resource_id: updated.account_resource_id ?? null,
    });
    setHistoryRefreshVersion(v => v + 1);
  }

  function mergeWorkflowIfNewer(existing: Record<string, unknown>, detail: Record<string, unknown>) {
    const existingRev = Number((existing.state_revision as number | undefined) ?? 0);
    const nextRev = Number((detail.state_revision as number | undefined) ?? existingRev);
    if (nextRev > 0 && existingRev > 0 && nextRev < existingRev) return existing;
    return { ...existing, ...detail };
  }

  function recordWorkflowUpdate(workflowId: string, detail: Record<string, unknown>) {
    setWorkflowResults(items => items.map(item =>
      String(item.workflow_id ?? "") === workflowId ? mergeWorkflowIfNewer(item, detail) : item));
    setWorkflowHistory(items => items.map(item => {
      if (item.workflow_id !== workflowId) return item;
      const merged = mergeWorkflowIfNewer(item.workflow ?? {}, detail);
      return merged === item.workflow ? item : { ...item, workflow: merged };
    }));
  }

  function includeKey(key: string) {
    setExcluded(items => {
      if (!items.includes(key)) return items;
      const next = items.filter(item => item !== key);
      if (active) writeSaved("tools-excluded", active, JSON.stringify(next));
      return next;
    });
  }

  function chooseAwsConnection(id: string) {
    setAwsConnection(id);
    if (active) writeSaved("aws", active, id);
    if (id) includeKey(id);
  }

  function chooseAzureConnection(id: string) {
    setAzureConnection(id);
    if (active) writeSaved("azure", active, id);
    if (id) includeKey(id);
  }

  function chooseGcpConnection(id: string) {
    setGcpConnection(id);
    if (active) writeSaved("gcp", active, id);
    if (id) includeKey(id);
  }

  function chooseKubeConnection(id: string) {
    setKubeConnection(id);
    if (active) writeSaved("kube", active, id);
    if (id) includeKey(id);
  }

  function clearStaleSelection(value: string, reset: (value: string) => void, name: string) {
    if (!value) return;
    reset("");
    if (active) writeSaved(name, active, "");
  }

  function setConnectionEnabled(id: string, enabled: boolean) {
    if (!enabled) {
      if (id === awsConnection) clearStaleSelection(awsConnection, setAwsConnection, "aws");
      if (id === azureConnection) clearStaleSelection(azureConnection, setAzureConnection, "azure");
      if (id === gcpConnection) clearStaleSelection(gcpConnection, setGcpConnection, "gcp");
      if (id === kubeConnection) clearStaleSelection(kubeConnection, setKubeConnection, "kube");
    }
    setExcluded(items => {
      if (enabled) {
        if (!items.includes(id)) return items;
        const next = items.filter(item => item !== id);
        if (active) writeSaved("tools-excluded", active, JSON.stringify(next));
        return next;
      }
      if (items.includes(id)) return items;
      const next = [...items, id];
      if (active) writeSaved("tools-excluded", active, JSON.stringify(next));
      return next;
    });
  }

  function reconcileInventory(toolKeys: string[], connectionIds: string[]) {
    const offered = new Set(toolKeys);
    const connections = new Set(connectionIds);
    setExcluded(items => {
      const next = items.filter(key => offered.has(key));
      if (next.length === items.length) return items;
      if (active) writeSaved("tools-excluded", active, JSON.stringify(next));
      return next;
    });
    const stale = (value: string) => Boolean(value) && (!connections.has(value) || excluded.includes(value));
    if (stale(awsConnection)) clearStaleSelection(awsConnection, setAwsConnection, "aws");
    if (stale(azureConnection)) clearStaleSelection(azureConnection, setAzureConnection, "azure");
    if (stale(gcpConnection)) clearStaleSelection(gcpConnection, setGcpConnection, "gcp");
    if (stale(kubeConnection)) clearStaleSelection(kubeConnection, setKubeConnection, "kube");
  }

  async function send(question: string, mode: string, taskType: string) {
    if (busy || !ready || !question.trim()) return false;
    const controller = new AbortController();
    stream.current = controller;
    setBusy(true);
    setPendingQuestion(question);
    setError("");
    setStructuredError(null);
    setAnswer("");
    setEvidence([]);
    setActivity([]);
    setModel("");
    setVerification(null);
    setWorkflowResults([]);
    setPlans([]);
    setProvenance(null);
    setModelResolution(null);
    setModelMode("");
    setRuntimeEngine("");
    setDelegations([]);
    setReGroundingApplied(false);
    setLocalDirectoryGrantRequired(null);
    setManagedInterrupt(null);
    setBudgetInterrupt(null);
    setManagedAuthStatus(null);
    setResumePhase("");
    setRecoveredRunId("");
    setWasRecovered(false);
    setActiveRun(""); setCancelRequested(false);
    let liveGraph = false;
    let lastSequence = 0;
    let reply = "";
    let id = active;
    let savedPrompt = false;
    let nextContext = context;
    function openSavedConversation(savedId: string) {
      const title = activeTitle.current || question.trim().replace(/\s+/g, " ").slice(0, 100);
      activeTitle.current = title;
      writeSaved("aws", savedId, awsConnection);
      writeSaved("azure", savedId, azureConnection);
      writeSaved("gcp", savedId, gcpConnection);
      writeSaved("kube", savedId, kubeConnection);
      writeSaved("tools-excluded", savedId, JSON.stringify(excluded));
      setRecent(items => [{
        ...nextContext, id: savedId,
        title,
        updated_at: Math.floor(Date.now() / 1000),
      }, ...items.filter(item => item.id !== savedId)].slice(0, 30));
      setActive(savedId);
      setLegacy(false);
      setContext(nextContext);
      remember(savedId);
    }
    try {
      const payload = {
        question, mode, task_type: taskType,
        use_agent_runtime: Boolean(awsConnection || azureConnection || gcpConnection || kubeConnection) || ["plan", "execute", "autopilot"].includes(mode),
        ...(awsConnection ? { aws_connection_id: awsConnection } : {}),
        ...(azureConnection ? { azure_connection_id: azureConnection } : {}),
        ...(gcpConnection ? { gcp_connection_id: gcpConnection } : {}),
        ...(kubeConnection ? { kube_connection_id: kubeConnection } : {}),
        ...(excluded.length ? { exclude_connection_ids: excluded } : {}),
        ...(active ? { conversation_id: active } : { ...context, new_conversation: true }),
      };
      await webClient.streamChat(base + "/chat", payload, event => {
        switch (event.type) {
          case "runtime": {
            if (event.sequence <= lastSequence) break;
            lastSequence = event.sequence;
            if (event.contractVersion) setRuntimeEngine(previous => previous || "deepagents");
            if (["run_started", "run_resumed"].includes(event.kind)) {
              liveGraph = event.payload.delivery !== "direct";
              setActiveRun(event.runId); setRecoveredRunId(event.runId); setWasRecovered(false); runConversation.current = id || active || "";
            } else if (event.kind === "response_snapshot" && typeof event.payload.text === "string") {
              reply = event.payload.text; setAnswer(reply);
            } else if (event.kind === "response_delta" && typeof event.payload.text === "string") {
              reply += event.payload.text; setAnswer(reply);
            } else if (event.kind === "cancellation_requested") {
              setCancelRequested(true);
            } else if (event.kind === "run_cancelled") {
              setActiveRun(""); setCancelRequested(false);
            } else if (event.kind === "run_completed") {
              setActiveRun(""); setCancelRequested(false);
            } else if (event.kind === "run_failed") {
              setActiveRun("");
            }
            const phaseEvent = ["auth_required", "auth_pending", "account_selection_required", "grant_required", "granted", "connected", "resumed", "completed", "cancelled", "approval_required", "interrupt", "managed_phase", "failed"].includes(event.kind);
            if (phaseEvent) {
              const phase = typeof event.payload.phase === "string" ? event.payload.phase : event.kind;
              if (phase === "auth_required" || phase === "auth_pending" || phase === "account_selection_required" || phase === "grant_required") {
                setResumePhase(phase === "auth_required" ? "waiting_for_authorization" : phase);
              } else if (phase === "granted" || phase === "connected" || phase === "resumed") {
                setResumePhase("resuming");
              } else if (phase === "completed") {
                setResumePhase("resumed");
              } else if (phase === "cancelled") {
                setResumePhase("cancelled");
              } else if (phase === "failed") {
                setResumePhase("failed");
              }
            }
            const act = activityFromEvent(event.kind, event.payload);
            if (act) {
              setActivity(items => {
                const next = act.callId ? items.filter(item => !(item.kind === act.kind && item.callId === act.callId)) : items;
                return [...next, act].slice(-100);
              });
            }
            if (["plan_created", "plan_updated", "plan_approval_required"].includes(event.kind)) {
              upsertPlan(planFromPayload(event.payload));
            }
            break;
          }
          // The final legacy delta is the canonical response snapshot; replace
          // streamed intermediate text rather than displaying duplicate content.
          case "delta": reply = liveGraph ? event.text : reply + event.text; setAnswer(reply); break;
          case "evidence": setEvidence(event.items as Evidence[]); break;
          case "project":
            nextContext = { repository_id: null, project_id: event.projectId };
            if (!context.project_id) onProject({ id: event.projectId, name: event.name });
            break;
          case "conversation_saved": id = event.conversationId; savedPrompt = true; remember(id); break;
          case "done":
            if (event.status) setSavedRunStatus(event.status);
            if (event.conversationId) id = event.conversationId;
            if (event.runtimeEngine) setRuntimeEngine(event.runtimeEngine);
            if (event.runId) { setRecoveredRunId(event.runId); setWasRecovered(false); }
            break;
          case "meta": applyMetaEvent(event); break;
          case "verification":
            setVerification(event.verification);
            setActivity(items => [...items, { kind: "verification", text: `Verification: ${event.verification.status}` }].slice(-100));
            break;
          case "workflow": {
            const result = event.result;
            const wfId = typeof result.workflow_id === "string" ? result.workflow_id : "";
            setWorkflowResults(items => {
              if (wfId && items.some(item => item.workflow_id === wfId)) {
                return items.map(item => item.workflow_id === wfId ? result : item);
              }
              return [...items, result];
            });
            break;
          }
          case "tool": if (!liveGraph) setActivity(items => [...items, {
            kind: "tool",
            text: `Recorded tool outcome: ${event.name} · ${event.allowed ? "allowed" : "blocked"}`,
            detail: [
              typeof event.detail.specialist === "string" ? event.detail.specialist : "",
              typeof event.detail.policy_decision === "string" ? `policy ${event.detail.policy_decision}` : "",
              plainText(typeof event.detail.reason === "string" ? event.detail.reason : typeof event.detail.summary === "string" ? event.detail.summary : ""),
            ].filter(Boolean).join(" · ") || undefined,
          }].slice(-100)); break;
          case "status": setActivity(items => [...items, { kind: "status", text: event.stage }].slice(-100)); break;
          case "plan": {
            const digest = event.digest || (typeof event.plan.digest === "string" ? event.plan.digest : "");
            const summary = typeof event.plan.summary === "string" ? event.plan.summary : "";
            upsertPlan({
              ...planFromPayload(event.plan),
              digest: digest || undefined,
              summary: summary || undefined,
            });
            setActivity(items => [...items, {
              kind: "plan",
              text: `Plan ${digest ? digest.slice(0, 12) : "recorded"} · approval required`,
              detail: summary || undefined,
            }].slice(-100));
            break;
          }
          case "interrupt": {
            setActiveRun("");
            setCancelRequested(false);
            const payload = event.payload as {
              requirement?: string; provider_id?: string; toolkit?: string; authorize_url?: string; attempt_id?: string;
              message?: string; repository_name?: string; resource_id?: string; connection_id?: string;
              reason?: string; kind?: string; resumable?: boolean; resume_from?: string | null;
              completed_stages?: string[]; incomplete_stages?: string[]; stages?: unknown[];
            } | undefined;
            const threadId = event.thread_id;
            const budget = budgetInterruptFromPayload(payload);
            if (budget) {
              setBudgetInterrupt(budget);
              setManagedInterrupt(null);
              setManagedAuthStatus(null);
              setResumePhase("");
            }
            const built = payload && threadId && !budget ? buildManagedInterrupt(threadId, payload as Record<string, unknown>) : null;
            if (built) {
              setManagedInterrupt(built);
              setResumePhase("waiting_for_authorization");
            }
            const text = budget ? "Run paused — resource limit reached"
              : typeof payload?.message === "string" && payload.message ? payload.message
              : event.reason === "provider_rate_limit" ? "Model provider paused this run."
              : ["turn_budget_exhausted", "whole_run_allowance_exhausted"].includes(event.reason || "") ? "The run reached its resource limit."
                : "The run paused for review.";
            setActivity(items => [...items, { kind: "interrupt", text }].slice(-100));
            break;
          }
          default: break;
        }
      }, { signal: controller.signal });
      if (controller.signal.aborted) return false;
      const pair = [{ role: "user", content: question }, { role: "assistant", content: reply }];
      setMessages(items => active ? [...items, ...pair] : pair);
      setAnswer("");
      if (id) {
        recoveredCheckKey.current = `${base}::${id}`;
        openSavedConversation(id);
      }
      return true;
    } catch (error) {
      if (!controller.signal.aborted) {
        if (savedPrompt && id) {
          setMessages(items => [...items, { role: "user", content: question }]);
          setAnswer("");
          openSavedConversation(id);
          recoveredCheckKey.current = ""; // the saved record says whether the run really ended
        }
        setActiveRun(""); setCancelRequested(false);
        if (error instanceof ApiError && error.details && typeof error.details === "object") {
          const details = error.details as Record<string, unknown>;
          setStructuredError({
            state: typeof details.state === "string" ? details.state : undefined,
            reason: typeof details.reason === "string" ? details.reason : error.message,
            details,
          });
        }
        setError(failureMessage(error));
      }
      return savedPrompt && !controller.signal.aborted;
    } finally {
      if (stream.current === controller) stream.current = null;
      if (!controller.signal.aborted) {
        setPendingQuestion("");
        setBusy(false);
      }
    }
  }

  // Read the persisted snapshot only. This never resumes or replays a run.
  async function refreshSavedProgress() {
    if (!active || !recoveredRunId || busy || activeRun || progressRefresh === "loading") return;
    const target = { active, recoveredRunId };
    setProgressRefresh("loading");
    try {
      const snapshot = await load<RunSnapshot>(base + "/conversations/" + encodeURIComponent(active)
        + "/runs/" + encodeURIComponent(recoveredRunId) + "/events?after=0");
      if (progressTarget.current.active !== target.active || progressTarget.current.recoveredRunId !== target.recoveredRunId
        || progressTarget.current.busy) return;
      if (snapshot.run_id && snapshot.run_id !== target.recoveredRunId) throw new Error("Unexpected run snapshot");
      const recorded: Activity[] = [];
      for (const event of snapshot.events || []) {
        const item = activityFromEvent(event.type, event.payload || {});
        if (!item) continue;
        const index = item.callId ? recorded.findIndex(old => old.kind === item.kind && old.callId === item.callId) : -1;
        if (index >= 0) recorded[index] = item;
        else recorded.push(item);
      }
      if (recorded.length) setActivity(recorded.slice(-100));
      applyResultMeta({
        drafted_plans: snapshot.drafted_plans,
        delegation_records: snapshot.delegation_records,
        delegations: snapshot.delegations,
        verification_status: snapshot.verification_status,
        verification_reasons: snapshot.verification_reasons,
        verification_checks: snapshot.verification_checks,
        unverified_claims: snapshot.unverified_claims,
      });
      const result = snapshot.result && typeof snapshot.result === "object" ? snapshot.result : {};
      const budget = budgetInterruptFromPayload(result.interrupt_payload);
      if (budget) setBudgetInterrupt(budget);
      else if (["COMPLETED", "FAILED", "CANCELLED"].includes(snapshot.status)) setBudgetInterrupt(null);
      setSavedRunStatus(snapshot.status);
      setProgressRefresh("loaded");
    } catch {
      if (progressTarget.current.active === target.active && progressTarget.current.recoveredRunId === target.recoveredRunId) {
        setProgressRefresh("error");
      }
    }
  }

  function renamed(saved: Conversation) {
    if (saved.id === active) activeTitle.current = saved.title;
    setRecent(items => items.map(item => item.id === saved.id ? { ...item, title: saved.title } : item));
  }

  // A new chat's name is its first question; the server shortens it, so it is read again once the reply is in.
  useEffect(() => {
    if (!hydrated || busy || !active) return;
    let current = true;
    load<Conversation>(base + "/conversations/" + encodeURIComponent(active))
      .then(saved => { if (current && saved?.title) renamed(saved); }).catch(() => { /* the name stays as it was */ });
    return () => { current = false; };
  }, [hydrated, busy, active, base]); // eslint-disable-line react-hooks/exhaustive-deps

  async function stop() {
    if (!activeRun || !runConversation.current || cancelRequested) return;
    try {
      const result = await post<{ status: string }>(base + "/conversations/" + encodeURIComponent(runConversation.current)
        + "/runs/" + encodeURIComponent(activeRun) + "/cancel", {});
      if (result.status === "CANCELLED") { setActiveRun(""); setCancelRequested(false); }
      else if (result.status === "CANCELLATION_REQUESTED") setCancelRequested(true);
      else { setActiveRun(""); setError("The run is no longer active. Review its recorded outcome."); }
    } catch (error) { setError(failureMessage(error)); }
  }

  function applyResumeResult(result: ResumeResult) {
    applyResultMeta({
      runtime_engine: result.runtime_engine,
      model_mode: result.model_mode,
      model_resolution: result.model_resolution,
      verification_status: result.verification_status,
      verification_reasons: result.verification_reasons,
      verification_checks: result.verification_checks,
      unverified_claims: result.unverified_claims,
      workflow_results: result.workflow_results,
      drafted_plans: result.drafted_plans,
      delegations: result.delegations ?? result.delegation_records,
      provenance: result.provenance,
      re_grounding_applied: result.re_grounding_applied,
    }, true);
    if (result.run_id) setRecoveredRunId(String(result.run_id));
  }

  async function resumeManaged(connectionId?: string, resourceId?: string, cancel = false) {
    if (!active || !managedInterrupt || busy) return;
    setBusy(true);
    setError("");
    setResumePhase(cancel ? "cancelling" : "resuming");
    try {
      const result = await post<ResumeResult & { interrupted?: boolean }>(
        `${base}/conversations/${encodeURIComponent(active)}/resume-managed`,
        {
          thread_id: managedInterrupt.thread_id,
          cancel,
          ...(connectionId ? { connection_id: connectionId } : {}),
          ...(resourceId ? { resource_id: resourceId } : {}),
        },
      );
      applyResumeResult(result);
      const stillInterrupted = Boolean(result.interrupted) || result.status === "INTERRUPTED";
      if (!stillInterrupted) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
      }
      setResumePhase(cancel ? "cancelled" : stillInterrupted ? "waiting_for_authorization" : "resumed");
      setActiveRun("");
      setCancelRequested(false);
      if (result.answer) setMessages(items => [...items, { role: "assistant", content: result.answer }]);
    } catch (failure) {
      const msg = failureMessage(failure);
      if (msg.includes("No interrupted run") || msg.includes("already being resumed")) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
        setActiveRun("");
        setCancelRequested(false);
        setResumePhase("");
      } else {
        setResumePhase("failed");
      }
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  async function grantManagedRepo(repositoryFullName: string) {
    const connId = managedAuthStatus?.connection_id;
    const trimmed = repositoryFullName.trim();
    if (!active || !connId || !trimmed || busy) return;
    setBusy(true);
    setError("");
    setResumePhase("granting_repository");
    try {
      const granted = await post<{ resource_id: string }>(
        `${base}/managed-integrations/${encodeURIComponent(connId)}/repositories/grant`,
        { repository_full_name: trimmed },
      );
      setManagedAuthStatus(prev => prev ? { ...prev, grant_ready: true, can_auto_resume: true } : prev);
      setResumePhase("resuming");
      const result = await post<ResumeResult & { interrupted?: boolean }>(
        `${base}/conversations/${encodeURIComponent(active)}/resume-managed`,
        {
          thread_id: managedInterrupt?.thread_id || "",
          cancel: false,
          connection_id: connId,
          resource_id: granted.resource_id,
        },
      );
      applyResumeResult(result);
      const stillInterrupted = Boolean(result.interrupted) || result.status === "INTERRUPTED";
      if (!stillInterrupted) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
      }
      setResumePhase(stillInterrupted ? "waiting_for_authorization" : "resumed");
      setActiveRun("");
      setCancelRequested(false);
      if (result.answer) setMessages(items => [...items, { role: "assistant", content: result.answer }]);
    } catch (failure) {
      const msg = failureMessage(failure);
      if (msg.includes("No interrupted run") || msg.includes("already being resumed")) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
        setActiveRun("");
        setCancelRequested(false);
        setResumePhase("");
      } else {
        setResumePhase("failed");
      }
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  async function resumeInterrupted(mode = "plan", taskType = "planning") {
    if (busy) return false;
    const effectiveMode = ["plan", "execute", "autopilot"].includes(mode) ? mode : "plan";
    const effectiveTask = ["chat", "planning", "coding", "review"].includes(taskType) ? taskType : "planning";
    return send(
      "Resume from the interrupted stage using the saved checkpointed evidence. Do not repeat completed stages.",
      effectiveMode,
      effectiveTask,
    );
  }

  return {
    recent, renamed, active, navigationVersion, title: activeTitle.current, context, messages, pendingQuestion, answer, evidence, activity, model, error, ready, busy, open, send, draft, setDraft,
    activeRun, cancelRequested, stop, verification, workflowResults, provenance, modelResolution, modelMode,
    runtimeEngine, delegations, reGroundingApplied, localDirectoryGrantRequired, resumePhase, structuredError, recoveredRunId, wasRecovered, plans,
    savedRunStatus, progressRefresh, refreshSavedProgress,
    awsConnection, chooseAwsConnection, azureConnection, chooseAzureConnection, gcpConnection, chooseGcpConnection,
    kubeConnection, chooseKubeConnection,
    excluded, setConnectionEnabled, reconcileInventory,
    loadEarlier, loadingEarlier, hasEarlier: messageCursor !== null,
    updateContext, workflowHistory, recordWorkflowUpdate, managedInterrupt, managedAuthStatus, grantManagedRepo, resumeManaged,
    budgetInterrupt, resumeInterrupted,
    reset: (next = generalContext) => clear(next, null, false),
    showEarlier: () => clear(context, null, true),
  };
}
