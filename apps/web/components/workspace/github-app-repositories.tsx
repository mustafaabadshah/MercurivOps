"use client";

import { useState } from "react";
import { failureMessage, load, post } from "../../lib/workspace-api";

type AppRepository = { github_id: number; name: string; private: boolean; project_id: string | null };

/** Lets an owner connect a repository the GitHub App can reach, so chat can open pull requests in it. */
export function GitHubAppRepositories({ base, refresh, openChat }: {
  base: string; refresh: () => Promise<void>; openChat: (project: string) => void;
}) {
  const [items, setItems] = useState<AppRepository[]>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function run(name: string, action: () => Promise<void>) {
    if (busy) return;
    setBusy(name); setError(""); setNotice("");
    try { await action(); } catch (failure) { setError(failureMessage(failure)); }
    finally { setBusy(""); }
  }

  const list = () => run("list", async () => setItems((await load<{ repositories: AppRepository[] }>(
    base + "/integrations/openconnector/github/app-repositories")).repositories));
  const connect = (item: AppRepository) => run(item.name, async () => {
    const done = await post<{ project_id: string; commit: string }>(
      base + "/integrations/openconnector/github/projects", { full_name: item.name });
    setItems(rows => rows?.map(row => row.github_id === item.github_id ? { ...row, project_id: done.project_id } : row));
    setNotice(`${item.name} is ${item.project_id ? "up to date" : "connected"} at commit ${done.commit.slice(0, 8)}.`);
    await refresh();
  });

  return <section className="card stack" aria-label="Repositories for pull requests" data-testid="github-app-repositories">
    <div className="section-row">
      <h2>Repositories for pull requests</h2>
      <button type="button" className={items ? "ghost" : "primary"} disabled={Boolean(busy)} onClick={() => void list()}>
        {busy === "list" ? "Reading from GitHub…" : items ? "Reload list" : "Connect repository"}</button>
    </div>
    <p className="muted">Connecting only reads the repository. Every pull request still needs your approval.</p>
    {error && <p role="alert" className="banner error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {items?.map(item => <div className="data-row" key={item.github_id}>
      <span><strong>{item.name}</strong>{item.private && <span className="pill">Private</span>}</span>
      <span className="row">
        <button type="button" className={item.project_id ? "ghost" : "primary"} disabled={Boolean(busy)} onClick={() => void connect(item)}>
          {busy === item.name ? "Reading files…" : item.project_id ? "Get latest commit" : "Connect"}</button>
        {item.project_id && <button type="button" disabled={Boolean(busy)} onClick={() => openChat(item.project_id!)}>Open chat</button>}
      </span>
    </div>)}
    {items && <p className="muted">{items.length ? "Missing a repository? " : "The GitHub App cannot reach any repository yet. "}
      <a href="https://github.com/settings/installations" target="_blank" rel="noreferrer">Give the GitHub App access on GitHub</a>,
      then reload the list.</p>}
  </section>;
}
