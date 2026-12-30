"use client";

import { FormEvent, useEffect, useState } from "react";
import ProjectContext from "../../app/project-context";
import { GitHubAppRepositories, useOpenConnector } from "./github-app-repositories";
import { ProjectLocalWorkspace } from "./project-local-workspace";
import { failureMessage, load, post, Project, Repository, User } from "../../lib/workspace-api";

type Available = { github_id: number; installation_id: number; name: string };
type Inspection = {
  repository: string; commit: string;
  stack: { indexed_files: number; languages: string[]; frameworks: string[] };
  security: { verdict: string; findings: { path: string; line: number; message: string }[] };
};

export function ProjectsView({ base, user, owner, repositories, projects, activeProject, selectProject, refresh, openChat, openPlans, openApps }: {
  base: string; user: User; owner: boolean; repositories: Repository[]; projects: Project[];
  activeProject: string; selectProject: (id: string) => void; refresh: () => Promise<void>; openChat: (id: string) => void; openPlans: (id: string) => void; openApps: () => void;
}) {
  const [available, setAvailable] = useState<Available[]>([]);
  const [discovered, setDiscovered] = useState(false);
  const [inspection, setInspection] = useState<Inspection>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [githubAccount, setGithubAccount] = useState<boolean>();
  const viaOpenConnector = useOpenConnector(base);

  useEffect(() => {
    const controller = new AbortController();
    load<{ connections: { provider_id: string; auth_strategy?: string; status: string; verified_at?: string }[] }>(
      base + "/connections/v31", controller.signal,
    ).then(result => {
      const account = result.connections.find(item => item.provider_id === "github" && item.auth_strategy === "oauth2_pkce");
      setGithubAccount(account ? account.status === "CONNECTED" && Boolean(account.verified_at) : user.github);
    }).catch(() => { if (!controller.signal.aborted) setGithubAccount(user.github); });
    return () => controller.abort();
  }, [base, user.github]);

  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try { await action(); } catch (error) { setError(failureMessage(error)); }
    finally { setBusy(false); }
  }

  function onboard(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const url = String(new FormData(form).get("url") || "").trim();
    if (!url) return;
    void run(async () => {
      await post(base + "/projects/onboard-url", { url });
      await refresh();
      form.reset();
      setNotice("Project saved. Inspect its indexed evidence below.");
    });
  }

  const others = <>
      <ProjectContext base={base} projects={projects} active={activeProject} select={selectProject} load={load} openChat={openChat}
        chooseSource={owner ? (project, source) => post(base + "/projects/" + encodeURIComponent(project) +
          "/sources/" + encodeURIComponent(source) + "/select") : undefined}
        localWorkspace={owner ? (id, reload) => <ProjectLocalWorkspace key={id} base={base} project={id} onSnapshot={reload} /> : undefined} />
      <section className="card stack">
        <div className="section-row"><h2>GitHub repositories</h2>
          {owner && githubAccount && !viaOpenConnector && <button disabled={busy} onClick={() => void run(async () => {
            setAvailable(await load<Available[]>(base + "/github/repositories"));
            setDiscovered(true);
          })}>List available repositories</button>}
          {owner && githubAccount === false && <button type="button" onClick={openApps}>Manage connections</button>}
        </div>
        {discovered && available.length === 0 && <p role="status">GitHub returned no available repositories.</p>}
        {available.map(item => <div className="data-row" key={item.github_id}>
          <strong>{item.name}</strong><button disabled={busy} onClick={() => void run(async () => {
            await post(base + "/repositories", { installation_id: item.installation_id, github_id: item.github_id });
            await refresh();
            setAvailable(rows => rows.filter(row => row.github_id !== item.github_id));
          })}>Connect repository</button>
        </div>)}
        {repositories.length === 0 && <div className="stack">
          <p className="muted">No repositories have been added to this workspace list yet. Account connections are shown in Connectors.</p>
          <button type="button" className="ghost" onClick={openApps}>View connectors</button>
        </div>}
        {repositories.map(repo => <div className="data-row" key={repo.id}>
          {/* A repository connected through Open Connector is never indexed, so there is no index state to report. */}
          <div><strong>{repo.name}</strong><div className="muted">
            {viaOpenConnector ? "Ready" : !repo.commit ? "Awaiting index"
              : `${repo.needs_index ? "Update available" : "Ready"} · Commit ${repo.commit.slice(0, 8)}`}
            {!viaOpenConnector && repo.partial && " · Partial snapshot"}
          </div></div>
          <div className="row">
            {!viaOpenConnector && <button disabled={busy} onClick={() => void run(async () => {
              await post(`${base}/repositories/${repo.id}/index`);
              await refresh();
            })}>{!repo.commit ? "Index repository" : repo.needs_index ? "Update" : "Read again"}</button>}
            {!viaOpenConnector && repo.commit && !repo.needs_index && <button disabled={busy} onClick={() => void run(async () => {
              setInspection(await load(`${base}/repositories/${repo.id}/intelligence`));
            })}>Inspect index</button>}
            <button onClick={() => openPlans(repo.id)}>Plans</button>
          </div>
        </div>)}
      </section>
      {owner && <form className="card stack" onSubmit={event => {
        event.preventDefault();
        const form = event.currentTarget;
        const name = String(new FormData(form).get("name") || "").trim();
        if (!name) return;
        void run(async () => {
          await post(base + "/projects", { name });
          await refresh(); form.reset(); setNotice("Project created. Add context when you need it.");
        });
      }}>
        <h2>Add a project</h2>
        <label>Project name<input name="name" maxLength={80} required /></label>
        <button className="primary" disabled={busy}>Create project</button>
      </form>}
      <form onSubmit={onboard} className="card stack">
        <h2>Import a repository</h2>
        <label>Repository URL<input name="url" type="url" placeholder="https://github.com/owner/repository" required /></label>
        <button className="primary" disabled={busy}>Onboard project</button>
      </form>
  </>;

  return <div className="workspace-sections">
    {error && <p role="alert" className="banner error">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {owner && viaOpenConnector ? <>
      <GitHubAppRepositories key={base} base={base} refresh={refresh} openChat={openChat} />
      <details className="workspace-sections more-options">
        <summary>Other ways to add projects, and project details</summary>
        {others}
      </details>
    </> : others}
    {inspection && <details className="card stack">
      <summary>Index inspection evidence</summary>
      <h2>{inspection.repository} · index evidence</h2>
      <p>{inspection.stack.indexed_files} files at <code>{inspection.commit.slice(0, 12)}</code></p>
      <div className="row">{[...new Set([...inspection.stack.languages, ...inspection.stack.frameworks])].map(item =>
        <span className="pill" key={item}>{item}</span>)}</div>
      <p>Security checks: {inspection.security.verdict}</p>
      {inspection.security.findings.map((item, index) => <p key={index}>
        <code>{item.path}:{item.line}</code> {item.message}</p>)}
    </details>}
  </div>;
}
