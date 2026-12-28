"use client";

import { useEffect, useRef } from "react";

const STAGES = ["Plan", "Check changes", "Pull request", "Run"];

/** Where a change stands, from plan to running app. */
export function StageBar({ stage }: { stage: number }) {
  return <ol className="stage-bar" aria-label="Progress of this change">
    {STAGES.map((label, index) => <li key={label} aria-current={index === stage ? "step" : undefined}
      data-done={index < stage || undefined}>{index < stage ? "✓ " : ""}{label}</li>)}
  </ol>;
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
