"use client";

import { useEffect, useState } from "react";

/** The one thing waiting for the person, kept above the message box.
 * Its button goes to the real one, so an approval is always pressed beside what it approves. */
export function NextStep() {
  const [anchor, setAnchor] = useState<HTMLDivElement | null>(null);
  const [step, setStep] = useState<{ label: string; target: HTMLElement } | null>(null);
  useEffect(() => {
    const root = anchor?.closest<HTMLElement>(".conversation");
    if (!root) return;
    const find = () => {
      // The latest card is the current step.
      const target = [...root.querySelectorAll<HTMLButtonElement>("button[data-next-step]:not(:disabled)")].at(-1);
      const label = target?.dataset.nextStep ?? "";
      setStep(previous => !target ? null
        : previous?.target === target && previous.label === label ? previous : { label, target });
    };
    find();
    const watch = new MutationObserver(find);
    watch.observe(root, { subtree: true, childList: true, attributes: true, attributeFilter: ["disabled", "data-next-step"] });
    return () => watch.disconnect();
  }, [anchor]);

  return <div ref={setAnchor}>
    {step && <div className="next-step" role="status">
      <span><strong>Next:</strong> {step.label}</span>
      <button type="button" className="primary" onClick={() => {
        // A button inside a folded section has no place to scroll to until the section is open.
        for (let part = step.target.closest("details"); part; part = part.parentElement?.closest("details") ?? null) part.open = true;
        step.target.scrollIntoView({ block: "center" });
        step.target.focus({ preventScroll: true });
      }}>Show me</button>
    </div>}
  </div>;
}
