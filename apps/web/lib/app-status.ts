"use client";

import { useCallback, useEffect, useSyncExternalStore } from "react";
import { load, WorkspaceApiError } from "./workspace-api";

export type Incident = { id: string; reason: string; since: number; logs: string };
export type AppStatus = {
  state: string; detail: string; commit?: string; url?: string; can_go_back?: boolean; terraform?: boolean;
  stopped_by_owner?: boolean; failed_commit?: string; incident?: Incident | null;
  /** What is wrong with the database or worker of an app that itself answers. */
  beside?: string;
};

/** The one answer to "what is the app doing?", read by the side panel, problem card, progress list and next step. */
export type Phase = "not_started" | "starting" | "running" | "stopped" | "crashed" | "not_responding" | "failed" | "unavailable";

export function appPhase(status: AppStatus): Phase {
  if (status.state === "BUILDING") return "starting";
  if (status.state === "HEALTHY" || status.state === "ROLLED_BACK") return "running";
  if (status.state === "UNHEALTHY") return "not_responding";
  // The container is still there but not running. Stop removes it, so this was not the owner's Stop button.
  if (status.state === "STOPPED") return "crashed";
  if (status.state === "FAILED") return "failed";
  if (status.state === "UNAVAILABLE") return "unavailable";
  return status.stopped_by_owner ? "stopped" : "not_started";
}

export function appText(status: AppStatus): string {
  if (status.state === "ROLLED_BACK") return "The new version failed. The previous one is running again.";
  return {
    not_started: "Not started here yet.",
    starting: "Starting. The first build can take several minutes.",
    running: "Running and answering its health check.",
    stopped: "Stopped by you.",
    crashed: "The app stopped unexpectedly.",
    not_responding: "Not responding: it started, but does not answer its health check.",
    failed: "Could not run this version.",
    unavailable: "Docker is not available. Start Docker Desktop; this updates by itself.",
  }[appPhase(status)];
}

export const isBroken = (phase: Phase) => phase === "crashed" || phase === "not_responding";

/** True when the version in trouble is one this chat's change made. Merge records keep the first 12 characters. */
export const fromChange = (commit: string | undefined, merged: string[]) =>
  Boolean(commit) && merged.some(sha => sha.length >= 7 && commit!.startsWith(sha));

type Snapshot = { status: AppStatus | null; failure: unknown };
type Store = { snapshot: Snapshot; listeners: Set<() => void>; timer: number; request: number; read: () => Promise<void> };

const EMPTY: Snapshot = { status: null, failure: null };
const stores = new Map<string, Store>();

function open(url: string): Store {
  const found = stores.get(url);
  if (found) return found;
  const store: Store = { snapshot: EMPTY, listeners: new Set(), timer: 0, request: 0, read: async () => {
    window.clearTimeout(store.timer);
    const request = ++store.request;
    let wait = 15_000;
    let next: Snapshot;
    try {
      const status = await load<AppStatus>(url);
      next = { status, failure: null };
      if (status.state === "BUILDING") wait = 3_000;
    } catch (failure) {
      const refused = failure instanceof WorkspaceApiError && failure.status < 500;
      // A refusal means there is nothing to show. A dropped connection keeps the last confirmed reading.
      next = { status: refused ? null : store.snapshot.status, failure };
      // Apps cannot run in this place now; a server may be connected later.
      if (refused) wait = 60_000;
    }
    // A newer read has started, or nothing is watching any more.
    if (request !== store.request || stores.get(url) !== store) return;
    store.snapshot = next;
    store.listeners.forEach(listener => listener());
    store.timer = window.setTimeout(() => void store.read(), wait);
  } };
  stores.set(url, store);
  return store;
}

/** Everyone watching the same app shares one reading of it, so no two parts of the screen can disagree. */
export function useAppStatus(url: string | null) {
  const subscribe = useCallback((listener: () => void) => {
    if (!url) return () => undefined;
    const store = open(url);
    store.listeners.add(listener);
    return () => {
      store.listeners.delete(listener);
      if (store.listeners.size) return;
      window.clearTimeout(store.timer);
      stores.delete(url);
    };
  }, [url]);
  const snapshot = useSyncExternalStore(subscribe, () => url ? stores.get(url)?.snapshot ?? EMPTY : EMPTY, () => EMPTY);
  // A box that has just appeared asks again rather than trusting an older reading.
  useEffect(() => { if (url) void open(url).read(); }, [url]);
  const refresh = useCallback(async () => { if (url) await open(url).read(); }, [url]);
  return { ...snapshot, refresh };
}
