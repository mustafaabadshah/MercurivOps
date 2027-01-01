"use client";

import { useEffect, useState } from "react";
import type { ActivityPlan } from "../../lib/activity";
import { appPhase, AppStatus, isBroken } from "../../lib/app-status";
import { type Conversation, load, type Project } from "../../lib/workspace-api";
import { AutoJobs } from "./auto-jobs";
import { relativeTime } from "./chat-summary";

type Broken = { project: Project; text: string };

/** What is waiting for the person, and the chats they were in. Each line comes from a recorded state. */
export function HomeLists({ base, recent, projects, waiting, open, choose }: {
  base: string; recent: Conversation[]; projects: Project[]; waiting: ActivityPlan[];
  open: (item: Conversation) => void; choose: (projectId: string) => void;
}) {
  const [broken, setBroken] = useState<Broken[]>([]);
  const [full, setFull] = useState<{ name: string; free_gb: number }[]>([]);
  useEffect(() => {
    load<{ drives?: { name: string; free_gb: number }[] }>(`${base}/low-space`)
      .then(found => setFull(found.drives ?? [])).catch(() => { /* says nothing about the drives */ });
  }, [base]);
  const [off, setOff] = useState("");
  const ids = projects.slice(0, 12).map(project => project.id).join();
  useEffect(() => {
    let current = true;
    setBroken([]);
    const look = () => void Promise.all(projects.slice(0, 12).map(async project => {
      try {
        const status = await load<AppStatus>(`${base}/projects/${encodeURIComponent(project.id)}/app-run`);
        const phase = appPhase(status);
        if (current) setOff(phase === "unavailable" ? status.detail : "");
        return status.incident && isBroken(phase) ? { project,
          text: phase === "crashed" ? "the app stopped unexpectedly" : "the app is not responding" } : null;
      } catch { return null; /* a status that cannot be read says nothing */ }
    })).then(found => { if (current) setBroken(found.filter((item): item is Broken => Boolean(item))); });
    look();
    // An app that came back must not stay on this list while the page is open.
    const timer = window.setInterval(() => { if (!document.hidden) look(); }, 30_000);
    return () => { current = false; window.clearInterval(timer); };
  }, [base, ids]); // eslint-disable-line react-hooks/exhaustive-deps

  return <div className="home-lists">
    {(waiting.length > 0 || broken.length > 0 || full.length > 0 || off) && <section aria-label="Needs your attention">
      <h3>Needs your attention</h3>
      <ul>
        {waiting.slice(0, 4).map(plan => {
          const chat = recent.find(item => item.id === plan.conversationId);
          const text = <><strong>Approval waiting</strong> {chat?.title ?? plan.summary}</>;
          return <li key={plan.plan_id ?? plan.digest ?? plan.summary}>{chat
            ? <button type="button" className="ghost" onClick={() => open(chat)}>{text}</button>
            : <a href={`/?conversation=${encodeURIComponent(plan.conversationId ?? "")}`}>{text}</a>}</li>;
        })}
        {off && <li className="low-space"><strong><span aria-hidden="true">⚠ </span>Your apps do not run</strong> and nobody watches them. {off}</li>}
        {full.map(drive => <li key={drive.name} className="low-space"><strong><span aria-hidden="true">⚠ </span>Drive {drive.name}</strong> has only {drive.free_gb} GB free.
          Apps and updates may fail. Empty the Recycle Bin or remove programs you do not use.</li>)}
        {broken.map(({ project, text }) => <li key={project.id}>
          <button type="button" className="ghost" onClick={() => {
            const chat = recent.find(item => item.project_id === project.id);
            if (chat) open(chat); else choose(project.id);
          }}><strong><span aria-hidden="true">⚠ </span>{project.name.split("/").at(-1)}</strong> {text}</button></li>)}
      </ul>
    </section>}
    <AutoJobs base={base} />
    {recent.length > 0 && <section aria-label="Continue where you left off">
      <h3>Continue where you left off</h3>
      <ul>{recent.slice(0, 3).map(item => <li key={item.id}>
        <button type="button" className="ghost" onClick={() => open(item)}>
          <span>{item.title}</span><small className="muted">{relativeTime(item.updated_at)}</small></button>
      </li>)}</ul>
    </section>}
  </div>;
}
