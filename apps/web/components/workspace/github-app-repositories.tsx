"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type AppRepository = { github_id: number; name: string; private: boolean; project_id: string | null };
type Access = { signed_in: boolean; reason: string; access_url: string | null; repositories: AppRepository[] };
type Connected = { project_id: string; commit: string };

// More newly allowed repositories than this are left for the user to pick: each one is read in full.
const AUTO_CONNECT = 3;

// The last list, shown at once on the next visit while GitHub is read again: that takes about ten seconds. Signing out removes it.
const KEPT = "mercurivops.repositories";
const seen = {
  get(base: string): Access | undefined { try { return JSON.parse(window.localStorage.getItem(KEPT) ?? "{}")[base]; } catch { return undefined; } },
  set(base: string, access: Access) { try { window.localStorage.setItem(KEPT, JSON.stringify({ [base]: access })); } catch { /* read again next time */ } },
  has(base: string) { return seen.get(base) !== undefined; },
  delete() { forgetSeenRepositories(); },
};
export const forgetSeenRepositories = () => { try { window.localStorage.removeItem(KEPT); } catch { /* nothing kept */ } };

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
  const [access, setAccess] = useState<Access | undefined>(() => seen.get(base));
  const [busy, setBusy] = useState(() => seen.has(base) ? "Checking GitHub for changes…" : "Reading from GitHub…");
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
    setNotice(item.project_id ? `${item.name} is up to date.` : `${item.name} is ready. You can now ask for a change.`);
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

  useEffect(() => {
    if (access?.signed_in) seen.set(base, access);
    else if (access) seen.delete();
  }, [base, access]);

  const read = useCallback(() => run(seen.has(base) ? "Checking GitHub for changes…" : "Reading from GitHub…", async () => {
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
  const allow = (label: string, look = "button primary") => access?.access_url
    ? <a className={look} href={access.access_url} target="_blank" rel="noreferrer" onClick={leave}>{label}</a> : null;
  const signedOut = access && !access.signed_in;
  if (only && wanted?.project_id && !notice) return null;

  const messages = <>
    {busy && <p role="status" className="repo-status"><span className="spinner" aria-hidden="true" />{busy}</p>}
    {!busy && notice && <p role="status" className="repo-status done"><span aria-hidden="true">✓</span>{notice}</p>}
    {error && <p role="alert" className="banner error">{error} <button type="button" className="ghost" onClick={() => void reload()}>Try again</button></p>}
    {signInUrl && <p><a href={signInUrl} target="_blank" rel="noreferrer">Continue to GitHub sign-in</a></p>}
  </>;

  // Inside a conversation this is one short question with one button.
  if (only) return <section className="card repo-ask" aria-label="Repository access" data-testid="chat-repository-access">
    <div className="section-row">
      <div>
        <strong>Allow changes to {only}?</strong>
        <p className="muted">Needed to open a pull request. Nothing changes without your approval.</p>
      </div>
      {signedOut && <button type="button" className="primary" disabled={Boolean(busy)} onClick={signIn}>Allow access</button>}
      {wanted && !wanted.project_id && <button type="button" className="primary" disabled={Boolean(busy)}
        onClick={() => void run("Connecting…", () => connect(wanted))}>Allow access</button>}
      {access?.signed_in && !wanted && allow("Allow access")}
    </div>
    {messages}
  </section>;

  const empty = access?.signed_in && !access.repositories.length;
  return <section className="card repo-panel" aria-label="Your repositories" data-testid="github-app-repositories">
    <div className="section-row">
      <div>
        <h2>Your repositories</h2>
        <p className="muted">Pick one and describe the change. You review it before a pull request opens.</p>
      </div>
      {access?.signed_in && !empty && allow("Add repository", "button")}
    </div>
    {messages}
    {(signedOut || empty) && <div className="repo-empty">
      <ol>
        <li className={empty ? "done" : ""}>Connect your GitHub account</li>
        <li>Choose which repositories to allow</li>
        <li>Ask for a change in chat</li>
      </ol>
      {signedOut ? <button type="button" className="primary" disabled={Boolean(busy)} onClick={signIn}>Connect GitHub</button>
        : allow("Choose repositories")}
      {empty && <p className="muted" role="note">No repositories are allowed yet. They appear here when you come back.</p>}
    </div>}
    {Boolean(access?.repositories.length) && <ul className="repo-list">{access!.repositories.map(item => {
      const [ownerName, shortName] = item.name.split("/");
      return <li key={item.github_id}>
        <span className="repo-avatar" aria-hidden="true">{(shortName || ownerName).charAt(0).toUpperCase()}</span>
        <span className="repo-title">
          <strong>{shortName || ownerName}</strong>
          <small>{ownerName} · {item.private ? "Private" : "Public"}</small>
        </span>
        <span className={`pill ${item.project_id ? "success" : "warn"}`}>{item.project_id ? "Ready" : "Not connected"}</span>
        <span className="repo-actions">
          {item.project_id
            ? <>
              <button type="button" className="ghost" disabled={Boolean(busy)} title="Read the newest commit from GitHub"
                onClick={() => void run("Reading the latest changes…", () => connect(item))}>Sync</button>
              {plan && <button type="button" onClick={() => plan(item.name)}>Plan deployment</button>}
              {openChat && <button type="button" className="primary"
                onClick={() => openChat(item.project_id!)}>Ask for a change</button>}
            </>
            : <button type="button" className="primary" disabled={Boolean(busy)}
              onClick={() => void run("Connecting…", () => connect(item))}>Connect</button>}
        </span>
      </li>;
    })}</ul>}
  </section>;
}
