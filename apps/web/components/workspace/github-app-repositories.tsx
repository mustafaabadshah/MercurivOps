"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type AppRepository = { github_id: number; name: string; private: boolean; project_id: string | null };
type Access = { signed_in: boolean; reason: string; access_url: string | null; repositories: AppRepository[] };
type Connected = { project_id: string; commit: string };

// More newly allowed repositories than this are left for the user to pick: each one is read in full.
const AUTO_CONNECT = 3;

/** True when GitHub is reached through Open Connector here. */
export function useOpenConnector(base: string) {
  const [active, setActive] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    load<{ provider: string; status: string }>(base + "/integrations/broker", controller.signal)
      .then(broker => setActive(broker.provider === "openconnector" && broker.status === "configured"))
      .catch(() => undefined);
    return () => controller.abort();
  }, [base]);
  return active;
}

/**
 * Sign in, allow repositories on GitHub, and they connect when the user comes back.
 * With `only`, it asks for that one repository, inside the conversation that needs it.
 */
export function GitHubAppRepositories({ base, only, refresh, openChat, plan, connected }: {
  base: string; only?: string; refresh: () => Promise<void>; openChat?: (project: string) => void;
  plan?: (name: string) => void; connected?: (name: string) => void;
}) {
  const [access, setAccess] = useState<Access>();
  const [busy, setBusy] = useState("Reading from GitHub…");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [signInUrl, setSignInUrl] = useState("");
  // Set when the user leaves for GitHub, with the repositories that were already allowed then.
  const away = useRef<{ before: Set<number> | null } | null>(null);
  const working = useRef(false);
  const lookAgain = useRef(false);
  // Parents pass new functions on every render; keeping the latest here stops the list reloading each time.
  const callbacks = useRef({ refresh, connected });
  useEffect(() => { callbacks.current = { refresh, connected }; });

  const connect = useCallback(async (item: AppRepository) => {
    setBusy(`Connecting ${item.name}…`);
    const done = await post<Connected>(base + "/integrations/openconnector/github/projects", { full_name: item.name });
    setAccess(current => current && { ...current, repositories: current.repositories.map(row =>
      row.github_id === item.github_id ? { ...row, project_id: done.project_id } : row) });
    setNotice(`${item.name} is ${item.project_id ? "up to date" : "connected"} at commit ${done.commit.slice(0, 8)}.`);
    const { refresh: refreshLists, connected: after } = callbacks.current;
    await refreshLists();
    after?.(item.name);
  }, [base]);

  const run = useCallback(async (label: string, action: () => Promise<void>) => {
    if (working.current) return;
    working.current = true;
    setBusy(label); setError("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { working.current = false; setBusy(""); }
  }, []);

  const read = useCallback(() => run("Reading from GitHub…", async () => {
    const found = await load<Access>(base + "/integrations/openconnector/github/app-repositories");
    setAccess(found);
    const left = away.current;
    if (!left || !found.signed_in) return;
    setSignInUrl("");
    const fresh = found.repositories.filter(item => !item.project_id && (only
      ? item.name.toLowerCase() === only.toLowerCase()
      : left.before !== null && !left.before.has(item.github_id)));
    // Stop watching once the trip to GitHub has produced something, so tab switches do not keep reading.
    const done = fresh.length > 0 || (left.before === null && found.repositories.length > 0);
    away.current = done ? null : { before: new Set(found.repositories.map(item => item.github_id)) };
    if (fresh.length <= AUTO_CONNECT) for (const item of fresh) await connect(item);
  }), [base, only, connect, run]);

  // Coming back while a read is still running asks for one more read instead of being lost.
  const reload = useCallback(async () => {
    if (working.current) { lookAgain.current = true; return; }
    do { lookAgain.current = false; await read(); } while (lookAgain.current);
  }, [read]);

  useEffect(() => { void reload(); }, [reload]);

  // Coming back from GitHub is the signal to look again.
  useEffect(() => {
    const back = () => { if (away.current && document.visibilityState === "visible") void reload(); };
    window.addEventListener("focus", back);
    document.addEventListener("visibilitychange", back);
    return () => { window.removeEventListener("focus", back); document.removeEventListener("visibilitychange", back); };
  }, [reload]);

  const leave = () => {
    away.current = { before: access?.signed_in ? new Set(access.repositories.map(item => item.github_id)) : null };
  };

  function signIn() {
    leave();
    // Opened before the request so the browser treats it as this click.
    const popup = window.open("", "_blank");
    if (popup) popup.opener = null;
    void run("Opening GitHub…", async () => {
      try {
        const link = await post<{ url?: string }>(base + "/integrations/openconnector/github/connect-link", {});
        if (!link.url || !/^https:\/\//i.test(link.url)) throw new Error("GitHub sign-in is not available right now.");
        if (popup) popup.location.href = link.url;
        else setSignInUrl(link.url);
      } catch (failure) { popup?.close(); throw failure; }
    });
  }

  const wanted = only ? access?.repositories.find(item => item.name.toLowerCase() === only.toLowerCase()) : undefined;
  const allow = (label: string) => access?.access_url
    ? <a className="button primary" href={access.access_url} target="_blank" rel="noreferrer" onClick={leave}>{label}</a> : null;
  const signedOut = access && !access.signed_in;
  if (only && wanted?.project_id && !notice) return null;

  return <section className="card stack" aria-label={only ? "Repository access" : "Repositories for pull requests"}
    data-testid={only ? "chat-repository-access" : "github-app-repositories"}>
    <div className="section-row">
      {only ? <strong>Pull requests need access to {only}</strong> : <h2>Repositories for pull requests</h2>}
      {signedOut && <button type="button" className="primary" disabled={Boolean(busy)} onClick={signIn}>
        {only ? "Allow access" : "Connect GitHub"}</button>}
      {only && wanted && !wanted.project_id && <button type="button" className="primary" disabled={Boolean(busy)}
        onClick={() => void run("Connecting…", () => connect(wanted))}>Allow access</button>}
      {only && access?.signed_in && !wanted && allow("Allow access")}
      {!only && access?.signed_in && allow("Add repositories on GitHub")}
    </div>
    <p className="muted">Connecting only reads the repository. Every pull request still needs your approval.</p>
    {busy && <p role="status">{busy}</p>}
    {!busy && notice && <p role="status">{notice}</p>}
    {error && <p role="alert" className="banner error">{error} <button type="button" className="ghost" onClick={() => void reload()}>Try again</button></p>}
    {signInUrl && <p><a href={signInUrl} target="_blank" rel="noreferrer">Continue to GitHub sign-in</a></p>}
    {!only && access?.repositories.map(item => <div className="data-row" key={item.github_id}>
      <span><strong>{item.name}</strong>{item.private && <span className="pill">Private</span>}</span>
      <span className="row">
        <button type="button" className={item.project_id ? "ghost" : "primary"} disabled={Boolean(busy)}
          onClick={() => void run("Connecting…", () => connect(item))}>{item.project_id ? "Get latest commit" : "Connect"}</button>
        {item.project_id && plan && <button type="button" disabled={Boolean(busy)} onClick={() => plan(item.name)}>Plan deployment</button>}
        {item.project_id && openChat && <button type="button" disabled={Boolean(busy)} onClick={() => openChat(item.project_id!)}>Open chat</button>}
      </span>
    </div>)}
    {!only && !busy && access?.signed_in && !access.repositories.length && <p role="status">No repositories are allowed yet. Add them on GitHub and they appear here.</p>}
  </section>;
}
