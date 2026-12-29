"use client";

import { type ReactNode, useState } from "react";
import { AppRun } from "./app-run";
import { DataVersions } from "./data-versions";
import { SlackAlerts } from "./slack-alerts";

/** One request for several jobs: only the asked steps, in order, each ticked when the records show it is done. */
export function GoalSteps({ base, project, conversation, wants, trained, change, stage, autoStart, onAutoStarted, onTrained, onProposed }: {
  base: string; project: string; conversation: string; onProposed: () => void;
  wants: { data: boolean; terraform: boolean; run: boolean; slack: boolean };
  /** The change training prepared for this request, "" for nothing to change, or unset before training. */
  autoStart: boolean; onAutoStarted: () => void;
  trained?: string; change: string; stage: number | null; onTrained: (proposal: string) => void;
}) {
  const [app, setApp] = useState({ state: "", terraform: false });
  const [alerting, setAlerting] = useState(false);
  const mine = Boolean(trained) && change === trained;
  const merged = trained === "" || (mine && (stage ?? 0) >= 4);
  // After new data, only the merged change itself running counts; an older version still answering does not.
  const running = app.state === "HEALTHY" && (!wants.terraform || app.terraform)
    && (!wants.data || trained === "" || (mine && stage === 5));
  const waiting = wants.data && !merged;

  const steps: { title: string; done: boolean; body: ReactNode }[] = [];
  if (wants.data) {
    steps.push({ title: "Track the data and train", done: trained !== undefined, body: <DataVersions base={base}
      project={project} conversation={conversation} onProposed={onProposed} onTrained={onTrained}
      autoStart={autoStart} onAutoStarted={onAutoStarted} /> });
    steps.push({ title: "Open and merge the pull request", done: merged, body: <p className="muted">
      {trained === "" ? "The code already has this model, so there is nothing to merge."
        : "Review the changes under “Proposed file changes” below, then open and merge the pull request."}</p> });
  }
  if (wants.run) steps.push({ title: wants.terraform ? "Run it with Terraform" : "Run it", done: running,
    body: <AppRun base={base} project={project} branch="" ask={!wants.terraform} terraform={wants.terraform}
      quiet={waiting ? "You can run it here after the merge." : ""}
      onState={(state, _commit, terraform) => setApp({ state, terraform })} /> });
  if (wants.slack) steps.push({ title: "Watch it and tell you on Slack", done: alerting,
    body: <SlackAlerts base={base} project={project} onState={setAlerting} /> });
  const now = steps.findIndex(step => !step.done);
  return <ol className="stack" data-testid="goal-steps" aria-label="Your steps" style={{ listStyle: "none", padding: 0, margin: 0 }}>
    {steps.map((step, index) => <li key={step.title} className={index === now ? "card stack turn-card" : "card stack"}>
      <strong>{step.done && <span aria-hidden="true">✓ </span>}Step {index + 1} of {steps.length}: {step.title}
        {step.done && <span className="pill">Done</span>}{index === now && <span className="pill warn">Now</span>}</strong>
      {step.body}
    </li>)}
  </ol>;
}
