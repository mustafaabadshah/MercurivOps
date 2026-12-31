"use client";

import { useEffect, useState } from "react";

type Step = { label: string; action: string; target: HTMLButtonElement };

/** The one thing waiting for the person, kept above the message box.
 * Its button opens the matching review. It never approves: that stays with the button inside the review. */
export function NextStep() {
  const [anchor, setAnchor] = useState<HTMLDivElement | null>(null);
  const [step, setStep] = useState<Step | null>(null);
  useEffect(() => {
    const root = anchor?.closest<HTMLElement>(".conversation");
    if (!root) return;
    const find = () => {
      // The highest priority wins: a crash of this chat's own change, or a key it needs (2), this chat's step (1), another app
      // problem (0). Among equals the latest card is the current one.
      const rank = (button: HTMLButtonElement) => Number(button.dataset.nextPriority ?? 1);
      const target = [...root.querySelectorAll<HTMLButtonElement>("button[data-next-step]:not(:disabled)")]
        .reduce<HTMLButtonElement | undefined>((best, button) => !best || rank(button) >= rank(best) ? button : best, undefined);
      const label = target?.dataset.nextStep ?? "";
      const action = target?.dataset.nextAction ?? "Show me";
      setStep(previous => !target ? null
        : previous?.target === target && previous.label === label && previous.action === action ? previous : { label, action, target });
    };
    find();
    const watch = new MutationObserver(find);
    watch.observe(root, { subtree: true, childList: true, attributes: true,
      attributeFilter: ["disabled", "data-next-step", "data-next-action", "data-next-priority"] });
    return () => watch.disconnect();
  }, [anchor]);

  function go({ target }: Step) {
    // A button inside a folded section has no place to scroll to until the section is open.
    for (let part = target.closest("details"); part; part = part.parentElement?.closest("details") ?? null) part.open = true;
    const review = target.closest<HTMLElement>("[data-next-review]");
    // Safe to press for the person: it only opens a review, or asks for a plan that still needs approval.
    if (target.dataset.nextPress !== undefined) {
      target.scrollIntoView({ block: "center" });
      target.focus({ preventScroll: true });
      target.click();
    } else if (review) {
      // The review from its top, with what it holds opened. The approve button is left for the person.
      review.querySelectorAll<HTMLDetailsElement>("details[data-review]").forEach(part => { part.open = true; });
      review.scrollIntoView({ block: "start" });
      review.focus({ preventScroll: true });
    } else {
      target.scrollIntoView({ block: "center" });
      target.focus({ preventScroll: true });
    }
  }

  return <div ref={setAnchor}>
    {step && <div className="next-step" role="status">
      <span><strong>Next:</strong> {step.label}</span>
      <button type="button" className="primary" onClick={() => go(step)}>{step.action}</button>
    </div>}
  </div>;
}
