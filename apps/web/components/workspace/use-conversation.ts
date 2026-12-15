"use client";

import { useEffect, useRef, useState } from "react";
import { Context, Conversation, Evidence, failureMessage, generalContext, load, Message, post, Project, put } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";

type Activity = { kind: string; text: string; callId?: string };
type MessagePage = { items: Message[]; next_cursor: number | null };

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
  const [managedInterrupt, setManagedInterrupt] = useState<{
    thread_id: string;
    payload: { requirement: string; provider_id: string; toolkit: string; authorize_url?: string; attempt_id?: string; message: string };
  } | null>(null);
  const [managedAuthStatus, setManagedAuthStatus] = useState<{
    status: string;
    connection_id?: string | null;
    grant_ready: boolean;
    can_auto_resume: boolean;
  } | null>(null);
  const runConversation = useRef("");
  const [hydrated, setHydrated] = useState(false);
  const stream = useRef<AbortController | null>(null);
  const earlierRequest = useRef<AbortController | null>(null);
  const activeTitle = useRef("");
  const repositoryId = context.repository_id;
  const projectId = context.project_id;
  const transcriptPath = (id: string) => base + "/conversations/" + encodeURIComponent(id) + "/messages";
  const autoResumedAttempt = useRef("");
  useEffect(() => () => stream.current?.abort(), []);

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
    let disposed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let cursor = 0;
    type Snapshot = { status: string; cancel_requested: boolean; next_sequence: number;
      events: { type: string; payload: Record<string, unknown> }[] };
    async function follow(runId: string) {
      try {
        const path = base + "/conversations/" + encodeURIComponent(active!) + "/runs/" + encodeURIComponent(runId);
        const snapshot = await load<Snapshot>(path + "/events?after=" + cursor);
        if (disposed) return;
        cursor = snapshot.next_sequence;
        const actions = snapshot.events.filter(item => ["tool_started", "tool_completed", "tool_failed"].includes(item.type));
        if (actions.length) setActivity(items => [...items, ...actions.map(item => ({ kind: "tool",
          text: `${item.type === "tool_started" ? "Started" : item.type === "tool_completed" ? "Finished" : "Failed"}: ${String(item.payload.name || "tool").replaceAll("_", " ")}` }))].slice(-100));
        if (snapshot.status === "ACTIVE") {
          setActiveRun(runId); runConversation.current = active!; setCancelRequested(snapshot.cancel_requested);
          timer = setTimeout(() => void follow(runId), 1500);
        } else {
          setActiveRun(""); setCancelRequested(false);
          if (snapshot.status === "COMPLETED") {
            try { await post(path + "/recover", {}); } catch (err) {
              if (!String(err).includes("409")) throw err;
            }
            const page = await load<MessagePage>(transcriptPath(active!));
            if (!disposed) { setMessages(page.items); setAnswer(""); }
          } else if (snapshot.status === "UNKNOWN") {
            setError("Execution outcome is unresolved. Review saved state before retrying; no work was replayed.");
          } else if (snapshot.status === "CANCELLED") {
            setActivity(items => [...items, { kind: "status", text: "Run cancelled. Accepted operations retain their recorded outcomes." }]);
          }
        }
      } catch (error) { if (!disposed) setError(failureMessage(error)); }
    }
    void load<{ id: string; status: string }[]>(base + "/conversations/" + encodeURIComponent(active) + "/runs").then(async runs => {
      if (disposed || !Array.isArray(runs)) return;
      const latest = runs[0];
      if (latest && ["ACTIVE", "INTERRUPTED", "UNKNOWN"].includes(latest.status)) {
        await post(base + "/conversations/" + encodeURIComponent(active) + "/runs/" + encodeURIComponent(latest.id) + "/recover", {});
        if (!disposed) await follow(latest.id);
      }
    }).catch(() => { /* Legacy/development histories may have no durable graph runs. */ });
    return () => { disposed = true; if (timer) clearTimeout(timer); };
  }, [base, active, ready, busy]);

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
    setActiveRun("");
    setCancelRequested(false);
    setReady(!savedId && !useLegacy);
    remember(savedId);
  }

  function open(item: Conversation) {
    if (busy) return;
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
      clear(next, null, false);
      return;
    }
    const updated = await put<Conversation>(
      base + "/conversations/" + encodeURIComponent(active) + "/context",
      {
        repository_id: next.repository_id ?? null,
        project_id: next.project_id ?? null,
        account_resource_id: next.account_resource_id ?? null,
      },
    );
    setContext({
      repository_id: updated.repository_id,
      project_id: updated.project_id,
      account_resource_id: updated.account_resource_id ?? null,
    });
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
    setAnswer("");
    setEvidence([]);
    setActivity([]);
    setModel("");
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
            if (["run_started", "run_resumed"].includes(event.kind)) {
              liveGraph = event.payload.delivery !== "direct";
              setActiveRun(event.runId); runConversation.current = id || "";
            } else if (event.kind === "response_snapshot" && typeof event.payload.text === "string") {
              reply = event.payload.text; setAnswer(reply);
            } else if (event.kind === "response_delta" && typeof event.payload.text === "string") {
              reply += event.payload.text; setAnswer(reply);
            } else if (["tool_started", "tool_completed", "tool_failed"].includes(event.kind)) {
              const callId = String(event.payload.call_id || "");
              const name = String(event.payload.name || "tool").replaceAll("_", " ");
              const text = `${event.kind === "tool_started" ? "Using" : event.kind === "tool_completed" ? "Finished" : "Failed"}: ${name}`;
              setActivity(items => [...items.filter(item => item.callId !== callId), { kind: "tool", text, callId }]);
            } else if (event.kind === "cancellation_requested") {
              setCancelRequested(true);
            } else if (event.kind === "run_cancelled") {
              setActivity(items => [...items, { kind: "status", text: "Run cancelled. Accepted operations retain their recorded outcomes." }]);
              setActiveRun(""); setCancelRequested(false);
            } else if (event.kind === "run_completed") {
              setActiveRun(""); setCancelRequested(false);
            } else if (event.kind === "run_failed") {
              setActivity(items => [...items, { kind: "status", text: "Execution stopped. Review saved run state before retrying." }]);
              setActiveRun("");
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
          case "done": id = event.conversationId; break;
          case "meta": if (event.model) setModel(event.provider ? `${event.provider} · ${event.model}` : event.model); break;
          case "tool": if (!liveGraph) setActivity(items => [...items, { kind: "tool", text: `Recorded tool outcome: ${event.name} · ${event.allowed ? "allowed" : "blocked"}` }]); break;
          case "status": setActivity(items => [...items, { kind: "status", text: event.stage }]); break;
          case "plan": setActivity(items => [...items, { kind: "plan", text: `Plan ${event.digest.slice(0, 12)} · approval required` }]); break;
          case "interrupt": {
            setActiveRun("");
            setCancelRequested(false);
            const payload = (event as unknown as { thread_id?: string; payload?: { requirement?: string; provider_id?: string; toolkit?: string; authorize_url?: string; attempt_id?: string; message?: string } }).payload;
            const threadId = (event as unknown as { thread_id?: string }).thread_id;
            if (payload?.requirement && threadId) {
              setManagedInterrupt({
                thread_id: threadId,
                payload: {
                  requirement: payload.requirement,
                  provider_id: payload.provider_id || "github",
                  toolkit: payload.toolkit || "github",
                  authorize_url: payload.authorize_url,
                  attempt_id: payload.attempt_id,
                  message: payload.message || "Authorization required.",
                },
              });
            }
            const text = payload?.message ? payload.message
              : event.reason === "provider_rate_limit" ? "Model provider paused this run."
              : ["turn_budget_exhausted", "whole_run_allowance_exhausted"].includes(event.reason || "") ? "The run reached its resource limit."
                : "The run paused for review.";
            setActivity(items => [...items, { kind: "interrupt", text }]);
            break;
          }
          default: break;
        }
      }, { signal: controller.signal });
      if (controller.signal.aborted) return false;
      const pair = [{ role: "user", content: question }, { role: "assistant", content: reply }];
      setMessages(items => active ? [...items, ...pair] : pair);
      setAnswer("");
      if (id) openSavedConversation(id);
      return true;
    } catch (error) {
      if (!controller.signal.aborted) {
        if (savedPrompt && id) {
          setMessages(items => [...items, { role: "user", content: question }]);
          setAnswer("");
          openSavedConversation(id);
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

  async function resumeManaged(connectionId?: string, resourceId?: string, cancel = false) {
    if (!active || !managedInterrupt || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await post<{ answer: string; status: string }>(
        `${base}/conversations/${encodeURIComponent(active)}/resume-managed`,
        {
          thread_id: managedInterrupt.thread_id,
          cancel,
          ...(connectionId ? { connection_id: connectionId } : {}),
          ...(resourceId ? { resource_id: resourceId } : {}),
        },
      );
      setManagedInterrupt(null);
      setManagedAuthStatus(null);
      setActiveRun("");
      setCancelRequested(false);
      setMessages(items => [...items, { role: "assistant", content: result.answer }]);
    } catch (failure) {
      const msg = failureMessage(failure);
      if (msg.includes("No interrupted run") || msg.includes("already being resumed")) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
        setActiveRun("");
        setCancelRequested(false);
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
    try {
      const granted = await post<{ resource_id: string }>(
        `${base}/managed-integrations/${encodeURIComponent(connId)}/repositories/grant`,
        { installation_id: 1, repository_id: 1, repository_full_name: trimmed },
      );
      setManagedAuthStatus(prev => prev ? { ...prev, grant_ready: true, can_auto_resume: true } : prev);
      const result = await post<{ answer: string; status: string }>(
        `${base}/conversations/${encodeURIComponent(active)}/resume-managed`,
        {
          thread_id: managedInterrupt?.thread_id || "",
          cancel: false,
          connection_id: connId,
          resource_id: granted.resource_id,
        },
      );
      setManagedInterrupt(null);
      setManagedAuthStatus(null);
      setActiveRun("");
      setCancelRequested(false);
      setMessages(items => [...items, { role: "assistant", content: result.answer }]);
    } catch (failure) {
      const msg = failureMessage(failure);
      if (msg.includes("No interrupted run") || msg.includes("already being resumed")) {
        setManagedInterrupt(null);
        setManagedAuthStatus(null);
        setActiveRun("");
        setCancelRequested(false);
      }
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  return {
    recent, active, navigationVersion, title: activeTitle.current, context, messages, pendingQuestion, answer, evidence, activity, model, error, ready, busy, open, send, draft, setDraft,
    activeRun, cancelRequested, stop,
    awsConnection, chooseAwsConnection, azureConnection, chooseAzureConnection, gcpConnection, chooseGcpConnection,
    kubeConnection, chooseKubeConnection,
    excluded, setConnectionEnabled, reconcileInventory,
    loadEarlier, loadingEarlier, hasEarlier: messageCursor !== null,
    updateContext, managedInterrupt, managedAuthStatus, grantManagedRepo, resumeManaged,
    reset: (next = generalContext) => clear(next, null, false),
    showEarlier: () => clear(context, null, true),
  };
}
