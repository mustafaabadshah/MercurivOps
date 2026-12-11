"use client";

import { useEffect, useRef, useState } from "react";
import { Context, Conversation, Evidence, failureMessage, generalContext, load, Message, Project } from "../../lib/workspace-api";
import { webClient } from "../../lib/web-client";

type Activity = { kind: string; text: string };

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
  const [legacy, setLegacy] = useState(true);
  const [context, setContext] = useState<Context>(generalContext);
  const [awsConnection, setAwsConnection] = useState("");
  const [azureConnection, setAzureConnection] = useState("");
  const [gcpConnection, setGcpConnection] = useState("");
  const [kubeConnection, setKubeConnection] = useState("");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [messages, setMessages] = useState<Message[]>([]);
  const [answer, setAnswer] = useState("");
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [activity, setActivity] = useState<Activity[]>([]);
  const [model, setModel] = useState("");
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [hydrated, setHydrated] = useState(false);
  const stream = useRef<AbortController | null>(null);
  useEffect(() => () => stream.current?.abort(), []);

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
        setActive(saved.id);
        setContext({ repository_id: saved.repository_id, project_id: saved.project_id });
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
    let current = true;
    const query = new URLSearchParams();
    if (active) query.set("conversation_id", active);
    else if (context.repository_id) query.set("repository_id", context.repository_id);
    else if (context.project_id) query.set("project_id", context.project_id);
    if (!active && !legacy) return;
    load<Message[]>(base + "/chat" + (query.size ? "?" + query : "")).then(items => {
      if (current) setMessages(items);
    }).catch(error => {
      if (current) setError(failureMessage(error));
    }).finally(() => { if (current) setReady(true); });
    return () => { current = false; };
  }, [base, active, legacy, context, hydrated]);

  function remember(id: string | null) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("conversation", id);
    else url.searchParams.delete("conversation");
    window.history.replaceState(null, "", url);
  }

  function clear(next: Context, savedId: string | null, useLegacy: boolean) {
    if (busy) return;
    setContext(next);
    setAwsConnection(savedId ? readSaved("aws", savedId) : "");
    setAzureConnection(savedId ? readSaved("azure", savedId) : "");
    setGcpConnection(savedId ? readSaved("gcp", savedId) : "");
    setKubeConnection(savedId ? readSaved("kube", savedId) : "");
    setExcluded(savedId ? readExcluded(savedId) : []);
    setActive(savedId);
    setLegacy(useLegacy);
    setMessages([]);
    setAnswer("");
    setActivity([]);
    setModel("");
    setEvidence([]);
    setError("");
    setReady(!savedId && !useLegacy);
    remember(savedId);
  }

  function open(item: Conversation) {
    clear({ repository_id: item.repository_id, project_id: item.project_id }, item.id, false);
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
    setError("");
    setAnswer("");
    setEvidence([]);
    setActivity([]);
    setModel("");
    let reply = "";
    let id = active;
    let nextContext = context;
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
          case "delta": reply += event.text; setAnswer(reply); break;
          case "evidence": setEvidence(event.items as Evidence[]); break;
          case "project":
            nextContext = { repository_id: null, project_id: event.projectId };
            if (!context.project_id) onProject({ id: event.projectId, name: event.name });
            break;
          case "done": id = event.conversationId; break;
          case "meta": if (event.model) setModel(event.provider ? `${event.provider} · ${event.model}` : event.model); break;
          case "tool": setActivity(items => [...items, { kind: "tool", text: `${event.name} · ${event.allowed ? "allowed" : "blocked"}` }]); break;
          case "status": setActivity(items => [...items, { kind: "status", text: event.stage }]); break;
          case "plan": setActivity(items => [...items, { kind: "plan", text: `Plan ${event.digest.slice(0, 12)} · approval required` }]); break;
          case "interrupt": {
            const text = event.reason === "provider_rate_limit" ? "Model provider paused this run."
              : event.reason === "turn_budget_exhausted" ? "The run reached its resource limit."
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
      if (id) {
        writeSaved("aws", id, awsConnection);
        writeSaved("azure", id, azureConnection);
        writeSaved("gcp", id, gcpConnection);
        writeSaved("kube", id, kubeConnection);
        writeSaved("tools-excluded", id, JSON.stringify(excluded));
        const saved = recent.find(item => item.id === id);
        const updated: Conversation = {
          ...nextContext, id, title: saved?.title ?? question.trim().replace(/\s+/g, " ").slice(0, 100),
          updated_at: Math.floor(Date.now() / 1000),
        };
        setRecent(items => [updated, ...items.filter(item => item.id !== id)].slice(0, 30));
        setActive(id);
        setLegacy(false);
        setContext(nextContext);
        remember(id);
      }
      return true;
    } catch (error) {
      if (!controller.signal.aborted) setError(failureMessage(error));
      return false;
    } finally {
      if (stream.current === controller) stream.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return {
    recent, active, context, messages, answer, evidence, activity, model, error, ready, busy, open, send,
    awsConnection, chooseAwsConnection, azureConnection, chooseAzureConnection, gcpConnection, chooseGcpConnection,
    kubeConnection, chooseKubeConnection,
    excluded, setConnectionEnabled, reconcileInventory,
    reset: (next = generalContext) => clear(next, null, false),
    showEarlier: () => clear(context, null, true),
  };
}
