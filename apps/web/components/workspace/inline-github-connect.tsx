"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type OpenConnectorStatus = {
  broker: { provider: string; status: string; self_hosted: boolean; base_url?: string | null };
  reachable: boolean;
  github_ready: boolean;
  github_connected: boolean;
  reason: string;
};

type GitHubRepoItem = {
  full_name: string;
  html_url: string;
  private: boolean;
  default_branch: string;
  language?: string | null;
  description?: string | null;
};

export function InlineGitHubConnectCard({
  base,
  openConnections,
  onSelectRepo,
}: {
  base: string;
  openConnections: () => void;
  onSelectRepo?: (repo: GitHubRepoItem) => void;
}) {
  const [status, setStatus] = useState<OpenConnectorStatus | null>(null);
  const [repos, setRepos] = useState<GitHubRepoItem[]>([]);
  const [reposLoaded, setReposLoaded] = useState(false);
  const [reposError, setReposError] = useState("");
  const [selectedRepo, setSelectedRepo] = useState("");
  const [connectState, setConnectState] = useState<"idle" | "opening" | "popup_open" | "popup_blocked" | "completed" | "closed_unconfirmed" | "error">("idle");
  const [continuationUrl, setContinuationUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const popupTimer = useRef<number | null>(null);

  const loadRepos = useCallback(async () => {
    setReposError("");
    try {
      const data = await load<{ connected: boolean; repos: GitHubRepoItem[]; reason?: string }>(
        base + "/integrations/openconnector/github/repos",
      );
      const nextRepos = data.repos || [];
      setRepos(nextRepos);
      setReposLoaded(true);
      setSelectedRepo(prev => {
        if (!prev) return "";
        return nextRepos.some(r => r.html_url === prev) ? prev : "";
      });
    } catch (err) {
      setReposError(failureMessage(err));
      setReposLoaded(true);
    }
  }, [base]);

  const checkStatus = useCallback(async () => {
    try {
      const data = await load<OpenConnectorStatus>(base + "/integrations/openconnector/status");
      setStatus(data);
      if (data.github_connected) {
        void loadRepos();
      }
      return data;
    } catch {
      return null;
    }
  }, [base, loadRepos]);

  useEffect(() => {
    let active = true;
    void load<OpenConnectorStatus>(base + "/integrations/openconnector/status")
      .then(data => {
        if (!active) return;
        setStatus(data);
        if (data.github_connected) {
          void loadRepos();
        }
      })
      .catch(() => {});
    return () => {
      active = false;
      if (popupTimer.current !== null) {
        window.clearInterval(popupTimer.current);
        popupTimer.current = null;
      }
    };
  }, [base, loadRepos]);

  const startInlineConnect = useCallback(async () => {
    setBusy(true);
    setConnectState("opening");
    setError("");
    setNotice("");
    setContinuationUrl("");
    try {
      const res = await post<{ ok: boolean; url?: string; message?: string; fix?: string }>(
        base + "/integrations/openconnector/github/connect-link",
        {},
      );
      if (res.url && /^https?:\/\//i.test(res.url)) {
        setContinuationUrl(res.url);
        const w = 620;
        const h = 720;
        const left = Math.max(0, Math.round(window.screenX + (window.outerWidth - w) / 2));
        const top = Math.max(0, Math.round(window.screenY + (window.outerHeight - h) / 2));
        const popup = window.open(
          res.url,
          "mercurivops_github_connect",
          `width=${w},height=${h},left=${left},top=${top},resizable=yes,scrollbars=yes`,
        );
        if (!popup) {
          setConnectState("popup_blocked");
          setNotice("Your browser blocked the sign-in popup. Use the Continue GitHub sign-in link below, then click Refresh status.");
          return;
        }
        setConnectState("popup_open");
        setNotice("Complete GitHub sign-in in the popup window — this chat will update automatically.");
        if (popupTimer.current !== null) window.clearInterval(popupTimer.current);
        popupTimer.current = window.setInterval(() => {
          if (popup.closed) {
            if (popupTimer.current !== null) {
              window.clearInterval(popupTimer.current);
              popupTimer.current = null;
            }
            void checkStatus().then(updated => {
              if (updated?.github_connected) {
                setConnectState("completed");
                setContinuationUrl("");
                setNotice("GitHub connected! Select a repository below to generate a deployment plan.");
              } else {
                setConnectState("closed_unconfirmed");
                setNotice("Sign-in window closed before completion was confirmed. Click Refresh status or continue using the link below.");
              }
            });
          }
        }, 800);
      } else {
        setConnectState("idle");
        setNotice(res.message || "Connect link created.");
      }
    } catch (err) {
      setConnectState("error");
      setError(failureMessage(err));
    } finally {
      setBusy(false);
    }
  }, [base, checkStatus]);

  const isConnected = Boolean(status?.github_connected);
  const needsAuthConfig = Boolean(status && status.broker.provider === "openconnector" && !status.github_ready);

  return (
    <section className="card stack" role="region" aria-label="Connect accounts" data-testid="chat-connect-account-card">
      <div className="row" style={{ justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "0.5rem" }}>
        <div className="row">
          <strong>{isConnected ? "GitHub connected" : "Connect GitHub"}</strong>
          {status && (
            <span className={`pill ${isConnected ? "success" : status.github_ready ? "info" : "warn"}`}>
              {isConnected ? "connected" : status.github_ready ? "ready" : "setup required"}
            </span>
          )}
        </div>
        <div className="row">
          <button
            type="button"
            className="primary"
            disabled={busy}
            onClick={() => void startInlineConnect()}
          >
            {busy ? "Opening…" : isConnected ? "Reconnect GitHub" : "Connect GitHub"}
          </button>
          <button type="button" className="ghost" disabled={busy} onClick={() => void checkStatus()}>
            Refresh status
          </button>
          <button type="button" className="ghost" onClick={openConnections}>
            Open Connectors
          </button>
        </div>
      </div>
      <small className="muted">
        {isConnected
          ? "Your GitHub session stays active until revoked. Mutating actions remain approval-gated."
          : needsAuthConfig
            ? "One-time app setup required: the workspace operator needs to add a GitHub OAuth / GitHub App Auth Config in Open Connector once. After that, every user signs in right here in one click."
            : "Sign in right here in a popup window — no need to leave this chat. Sessions stay active until revoked, and mutating actions remain approval-gated."}
      </small>
      {notice && <p role="status">{notice}</p>}
      {(connectState === "popup_blocked" || connectState === "closed_unconfirmed") && continuationUrl && (
        <p>
          <a href={continuationUrl} target="_blank" rel="noopener noreferrer">
            Continue GitHub sign-in
          </a>
        </p>
      )}
      {error && <p className="banner error" role="alert">{error}</p>}
      {isConnected && (
        <div className="stack" style={{ marginTop: "0.25rem" }}>
          <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap", alignItems: "center" }}>
            <label className="sr-only" htmlFor="inline-gh-repo-select">Select GitHub repository</label>
            <select
              id="inline-gh-repo-select"
              value={selectedRepo}
              onChange={e => setSelectedRepo(e.target.value)}
              disabled={!repos.length}
              style={{ flex: "1 1 240px" }}
            >
              {repos.length === 0 ? (
                <option value="">{reposLoaded ? "No repositories found" : "Loading repositories…"}</option>
              ) : (
                <option value="">Select a repository…</option>
              )}
              {repos.map(r => (
                <option key={r.html_url} value={r.html_url}>
                  {r.full_name}{r.private ? " (private)" : ""}{r.language ? ` · ${r.language}` : ""}
                </option>
              ))}
            </select>
            {onSelectRepo && (
              <button
                type="button"
                className="primary"
                disabled={!selectedRepo}
                onClick={() => {
                  const chosen = repos.find(r => r.html_url === selectedRepo);
                  if (chosen) onSelectRepo(chosen);
                }}
              >
                Plan deployment
              </button>
            )}
          </div>
          {reposError && <small className="banner error" role="alert">{reposError}</small>}
        </div>
      )}
    </section>
  );
}
