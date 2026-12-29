"use client";

import type { ReactNode } from "react";
import { AppRun } from "./app-run";
import { DataVersions } from "./data-versions";
import { SlackAlerts } from "./slack-alerts";

/** One request for several jobs: only the asked steps, in the order they have to happen. */
export function GoalSteps({ base, project, conversation, wants, onProposed }: {
  base: string; project: string; conversation: string; onProposed: () => void;
  wants: { data: boolean; terraform: boolean; run: boolean; slack: boolean };
}) {
  const steps: { title: string; body: ReactNode }[] = [];
  if (wants.data) {
    steps.push({ title: "Track the data and train", body: <DataVersions base={base} project={project}
      conversation={conversation} onProposed={onProposed} /> });
    steps.push({ title: "Open and merge the pull request",
      body: <p className="muted">Review the changes under “Proposed file changes” below, then open and merge the pull request.</p> });
  }
  if (wants.run) steps.push({ title: wants.terraform ? "Run it with Terraform" : "Run it", body: <>
    {wants.data && <p className="muted">Do this after the merge, so the new model runs.</p>}
    <AppRun base={base} project={project} branch="" ask={!wants.terraform} terraform={wants.terraform} />
  </> });
  if (wants.slack) steps.push({ title: "Watch it and tell you on Slack",
    body: <SlackAlerts base={base} project={project} /> });
  return <ol className="stack" data-testid="goal-steps" aria-label="Your steps" style={{ listStyle: "none", padding: 0, margin: 0 }}>
    {steps.map((step, index) => <li key={step.title} className="card stack">
      <strong>Step {index + 1} of {steps.length}: {step.title}</strong>
      {step.body}
    </li>)}
  </ol>;
}
