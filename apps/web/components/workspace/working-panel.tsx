"use client";

import { useEffect, useState } from "react";
import type { Activity } from "./conversation-types";

/** Plain words for the tools people meet most: [while it runs, once it is done]. */
const plain: Record<string, [string, string]> = {
  "discover agent tools": ["Looking at what I can use", "Looked at what I can use"],
  "retrieve repository evidence": ["Reading your repository", "Read your repository"],
  "propose plan changes": ["Writing the file changes", "Wrote the file changes"],
  "draft governed plan": ["Writing the plan", "Wrote the plan"],
};

/** A recorded tool name as the finished step a person reads. */
export function doneWords(name: string) {
  return plain[name]?.[1] ?? name.charAt(0).toUpperCase() + name.slice(1);
}

/** What is happening right now, built only from recorded events. */
export function WorkingPanel({ activity, fallback, writing }: {
  activity: Activity[]; fallback: string; writing: boolean;
}) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds(count => count + 1), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const steps = activity.flatMap(item => {
    const match = item.kind === "tool" ? /^(Started|Finished|Failed): (.+)$/.exec(item.text) : null;
    if (!match || match[2] === "task") return [];
    const [, phase, name] = match;
    const words = plain[name];
    const sentence = name.charAt(0).toUpperCase() + name.slice(1);
    return [{ phase, label: words ? words[phase === "Finished" ? 1 : 0] : sentence }];
  });
  const current = steps.filter(step => step.phase === "Started").at(-1);
  const latest = activity.at(-1);
  const headline = current ? `${current.label}…`
    : writing ? "Writing the answer…"
    : latest?.kind === "tool" ? "Thinking about the next step…"
    : fallback;
  const done = steps.filter(step => step !== current);

  return <div className="working-panel">
    <div className="chat-progress">
      <span className="chat-progress-indicator" aria-hidden="true" />
      <span role="status">{headline}</span>
      <span className="working-time" aria-hidden="true">{seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`}</span>
    </div>
    {seconds >= 20 && <small className="muted">The model is still working. A free model can take a minute or more.</small>}
    {done.length > 0 && <ul className="step-lines" aria-label="Work in progress">
      {done.map((step, index) => <li key={index} data-failed={step.phase === "Failed" || undefined}
        data-running={step.phase === "Started" || undefined}>{step.label}</li>)}
    </ul>}
    {activity.length > 0 && <details className="working-technical">
      <summary>Technical details</summary>
      <ol>{activity.map((item, index) => <li key={index}>{item.text}
        {item.detail && <small className="muted"> · {item.detail}</small>}</li>)}</ol>
    </details>}
  </div>;
}
