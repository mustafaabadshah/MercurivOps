"use client";

import { useEffect, useRef } from "react";
import type { Phase } from "../../lib/app-status";

const STAGES = ["Plan", "Review", "Pull request", "Merge", "Run"];
const NOW = ["Your turn: read and approve the plan", "Your turn: check the changes", "Opening the pull request…",
  "Your turn: merge the pull request", "Your turn: run the app", "All done. Your app is running."];

/** What the last step says once the change is merged: the app's own state, never "run it" over a broken app. */
const APP_NOW: Partial<Record<Phase, string>> = {
  starting: "The app is starting…",
  running: "An older version is running. Your turn: run the latest one.",
  stopped: "You stopped the app. Run it again when you are ready.",
  crashed: "The app stopped unexpectedly. Plan a fix or run it again.",
  not_responding: "The app is not responding. Plan a fix or go back.",
  failed: "The app did not start. “Your app” says why.",
  unavailable: "Docker is not available, so the app cannot be run yet.",
};

const FAILED_NOW = "This change failed when it was started, so the version before is running again. Ask for a fix here.";

/** The task list for a change, from plan to running app. It ticks only what the records show. */
export function TaskCard({ stage, working, app, failed }: { stage: number; working: string; app?: Phase | null; failed?: boolean }) {
  return <div className="task-card">
    <ol aria-label="Progress of this change">
      {STAGES.map((label, index) => <li key={label} aria-current={index === stage ? "step" : undefined}
        data-done={index < stage || undefined}>{index < stage ? "✓ " : ""}{label}</li>)}
    </ol>
    <p role="status">{working || (stage === 4 && failed && app === "running" && FAILED_NOW) || (stage === 4 && app && APP_NOW[app]) || NOW[stage]}</p>
  </div>;
}

/** The running app, apart from the conversation: a side column on wide screens, a fold on narrow ones.
 * It stays hidden until something is put into it. */
export function AppPanel({ slot }: { slot: (element: HTMLDivElement | null) => void }) {
  const panel = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (window.matchMedia("(min-width: 1200px)").matches && panel.current) panel.current.open = true;
  }, []);
  // Opens by itself while something is being built, so the progress is not hidden in a closed fold.
  useEffect(() => {
    const box = panel.current;
    if (!box) return;
    const watch = new MutationObserver(() => { if (box.querySelector(".spinner")) box.open = true; });
    watch.observe(box, { subtree: true, childList: true });
    return () => watch.disconnect();
  }, []);
  return <aside className="app-panel" aria-label="Your app">
    <details ref={panel}>
      <summary>Your app</summary>
      <div className="app-slot stack" ref={slot} />
    </details>
  </aside>;
}
