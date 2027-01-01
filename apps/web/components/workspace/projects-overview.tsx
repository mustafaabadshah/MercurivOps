"use client";

import { useEffect, useState } from "react";
import { appPhase, type AppStatus, type Phase } from "../../lib/app-status";
import { load, type Project } from "../../lib/workspace-api";
import type { Security } from "./app-security";
import { AutoJobs } from "./auto-jobs";

const WORDS: Record<Phase, [string, string]> = {
  starting: ["Starting", "info"], running: ["Running", "success"], not_responding: ["Not answering", "danger"], crashed: ["Stopped by itself", "danger"],
  failed: ["Did not start", "danger"], unavailable: ["Cannot be asked", "warn"], stopped: ["Stopped by you", ""], not_started: ["Not running", ""],
};
type Seen = { app: AppStatus | null; security: Security | null };

/** Every project on one page: what runs, its link, and whether its security check found something. */
export function ProjectsOverview({ base, projects, choose }: { base: string; projects: Project[]; choose: (id: string) => void }) {
  const [seen, setSeen] = useState<Record<string, Seen>>({});
  const ids = projects.map(project => project.id).join();
  useEffect(() => {
    let current = true;
    const look = () => projects.forEach(project => {
      const root = `${base}/projects/${encodeURIComponent(project.id)}`;
      void Promise.all([load<AppStatus>(`${root}/app-run`).catch(() => null), load<Security>(`${root}/app-security`).catch(() => null)])
        .then(([app, security]) => { if (current) setSeen(all => ({ ...all, [project.id]: { app, security } })); });
    });
    look();
    const timer = window.setInterval(() => { if (!document.hidden) look(); }, 30_000);
    return () => { current = false; window.clearInterval(timer); };
  }, [base, ids]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!projects.length) return <p className="muted">No projects yet. Add one on the Projects page.</p>;
  const off = Object.values(seen).find(item => item.app?.state === "UNAVAILABLE")?.app?.detail;
  return <>
    {off && <p className="banner" role="alert">Your apps do not run now and nobody watches them. {off}</p>}
    <div className="home-lists"><AutoJobs base={base} /></div>
    <ul className="overview-list" aria-label="All projects" data-testid="projects-overview">{projects.map(project => {
    const found = seen[project.id];
    const [word, tone] = !found ? ["Checking…", ""] : found.app ? WORDS[appPhase(found.app)] : ["Not known", "warn"];
    const last = found?.security?.last;
    return <li key={project.id} className="card">
      <button type="button" className="overview-open" onClick={() => choose(project.id)}><strong>{project.name.split("/").at(-1)}</strong></button>
      <span className={`pill ${tone}`}>{word}</span>
      <small className="muted">{found?.app?.commit ? <>Version <code>{found.app.commit.slice(0, 7)}</code></> : found && "No version runs"}
        {found?.app?.incident && `. ${found.app.incident.reason}`}
        {found?.app?.url && last && !last.problem && `. ${last.serious ? `${last.serious} serious security holes have a fix` : "No serious security holes"}`}</small>
      {found?.app?.url && <a href={found.app.url} target="_blank" rel="noreferrer">Open the app</a>}
    </li>;
  })}</ul></>;
}
