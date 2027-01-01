"use client";

import { useEffect, useState } from "react";
import { load } from "../../lib/workspace-api";

type Job = { conversation_id: string; project: string; title: string; state: string; said: string };
const NAME: Record<string, string> = { WORKING: "Working", YOU: "Waiting for you", STOPPED: "Stopped" };

/** Every chat where Auto-approve works, waits for the person, or stopped in the last day. */
export function AutoJobs({ base }: { base: string }) {
  const [jobs, setJobs] = useState<Job[]>([]);
  useEffect(() => {
    let current = true;
    const look = () => void load<Job[]>(`${base}/auto-jobs`).then(found => { if (current && Array.isArray(found)) setJobs(found); })
      .catch(() => { /* the last reading stays */ });
    look();
    const timer = window.setInterval(() => { if (!document.hidden) look(); }, 15_000);
    return () => { current = false; window.clearInterval(timer); };
  }, [base]);
  if (!jobs.length) return null;
  return <section aria-label="Auto-approve" className="auto-jobs">
    <h3>Auto-approve</h3>
    <ul>{jobs.map(job => <li key={job.conversation_id}><a href={`/?conversation=${encodeURIComponent(job.conversation_id)}`}>
      <strong>{NAME[job.state] ?? job.state}</strong> {job.project.split("/").at(-1)}: {job.title}
      {job.said && <small className="muted">{job.said}</small>}</a></li>)}</ul>
  </section>;
}
