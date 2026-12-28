"use client";

import { useEffect, useState } from "react";
import { failureMessage, post, request } from "../../lib/workspace-api";
import { Modal } from "./modal";

const authorizeEndpoints: Record<string, string> = {
  github: "https://github.com/login/oauth/authorize",
  gitlab: "https://gitlab.com/oauth/authorize",
};
type Attempt = { id: string; url: string; expires_at: number };
let nativeOpen: ((url: string) => Promise<void>) | undefined;

export function configureAccountBrowser(open: (url: string) => Promise<void>) {
  nativeOpen = open;
}

export function AccountAuthorization({ base, provider, name, configured, composioAvailable = false, close, connected, additional = false }: {
  base: string; provider: string; name: string; configured: boolean | undefined;
  composioAvailable?: boolean; close: () => void; connected: () => Promise<void>;
  additional?: boolean;
}) {
  const [attempt, setAttempt] = useState<Attempt>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [opening, setOpening] = useState(false);
  const root = base + "/account-authorization";

  useEffect(() => {
    if (!attempt) return;
    const controller = new AbortController();
    let timer: number;
    async function check() {
      if (!attempt || controller.signal.aborted) return;
      if (Date.now() >= attempt.expires_at * 1000) {
        setError("The authorization expired. Start again.");
        setAttempt(undefined);
        return;
      }
      try {
        const response = await request(`${root}/attempts/${attempt.id}/complete`, {}, "POST", controller.signal);
        const { status } = await response.json() as { status: string };
        if (controller.signal.aborted) return;
        if (status === "connected") { await connected(); return; }
        if (!["pending", "processing"].includes(status)) {
          setError(status === "denied" ? "Authorization was declined. You can start again."
            : "The account could not be authorized. You can start again.");
          setAttempt(undefined);
          return;
        }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError(failureMessage(failure));
          setAttempt(undefined);
        }
        return;
      }
      if (!controller.signal.aborted) timer = window.setTimeout(check, 1500);
    }
    timer = window.setTimeout(check, 1000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [attempt, root, connected]);

  async function start() {
    setBusy(true);
    setError("");
    try {
      const result = await post<Attempt>(`${root}/${provider}/start${additional ? "?additional=true" : ""}`);
      const url = new URL(result.url);
      if (`${url.origin}${url.pathname}` !== authorizeEndpoints[provider] || url.username || url.password || url.hash) {
        throw new Error("The provider returned an unexpected authorization link.");
      }
      setAttempt(result);
    } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(false); }
  }

  async function cancel() {
    if (attempt) {
      setBusy(true);
      try { await post(`${root}/attempts/${attempt.id}/cancel`); }
      catch (failure) { setError(failureMessage(failure)); setBusy(false); return; }
    }
    close();
  }

  return <Modal label={`Connect ${name}`} onClose={() => void cancel()}><section className="stack app-authorization">
    <h2>Connect {name}</h2>
    {configured === undefined ? <p role="status">Checking availability…</p>
      : !configured ? (
        provider === "github" && composioAvailable
          ? <p>GitHub is available via Composio-managed in-chat authorization. Ask a GitHub question in Chat to connect your account automatically, or ask an administrator to configure direct GitHub App OAuth.</p>
          : <p>Sign-in will be available after your platform administrator registers the {name} app.</p>
      )
        : <p>Sign in to {name} and review the requested permissions. Your account is private to you.</p>}
    {error && <p role="alert">{error}</p>}
    {attempt ? <>
      {nativeOpen ? <button type="button" className="primary" disabled={opening} onClick={async () => {
        setOpening(true);
        try { await nativeOpen?.(attempt.url); } catch (failure) { setError(failureMessage(failure)); }
        finally { setOpening(false); }
      }}>Open {name} in browser</button>
        : <a className="app-auth-link" href={attempt.url} target="_blank" rel="noopener noreferrer">Open {name} sign-in</a>}
      <p role="status">Waiting for authorization. Return here after signing in.</p>
    </> : configured && <button className="primary" type="button" disabled={busy} onClick={() => void start()}>Continue to {name}</button>}
    <button className="ghost" type="button" disabled={busy || opening} onClick={() => void cancel()}>Cancel</button>
  </section></Modal>;
}
