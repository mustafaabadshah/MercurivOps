"use client";

import { type ReactNode, useState } from "react";
import type { Conversation } from "../../lib/workspace-api";
import { AppRun } from "./app-run";
import { AppSettings } from "./app-settings";
import { AskChatbot, CHATBOT_KEYS, PrepareChatbot } from "./chatbot";
import { DataVersions } from "./data-versions";
import { KubernetesApp } from "./kubernetes-app";
import { SlackAlerts } from "./slack-alerts";

/** One request for several jobs: only the asked steps, in order, each ticked when the records show it is done. */
export function GoalSteps({ base, project, conversation, wants, askedAt = 0, madeAt = 0, mergeSha = "", trained, change, stage, autoStart, onAutoStarted, onTrained, onProposed, request = "", onChatbot }: {
  base: string; project: string; conversation: string; onProposed: () => void;
  /** For a new chatbot: the owner's sentence, and the chat its files were prepared in. */
  request?: string; onChatbot?: (conversation: Conversation, askedAt: number) => void;
  wants: { data: boolean; code?: boolean; chatbot?: boolean; terraform: boolean; run: boolean; slack: boolean; kubernetes?: boolean };
  /** A code change belongs to this request when it was prepared after the request was made. */
  askedAt?: number; madeAt?: number; mergeSha?: string;
  /** The change training prepared for this request, "" for nothing to change, or unset before training. */
  autoStart: boolean; onAutoStarted: () => void;
  trained?: string; change: string; stage: number | null; onTrained: (proposal: string) => void;
}) {
  const [app, setApp] = useState({ state: "", commit: "", terraform: false });
  const [cluster, setCluster] = useState({ state: "", commit: "" });
  const [alerting, setAlerting] = useState(false);
  const [keys, setKeys] = useState<string[] | null>(null); // names still missing
  const [answered, setAnswered] = useState("");
  const mine = wants.code ? stage !== null && madeAt >= askedAt - 5 : Boolean(trained) && change === trained;
  const reached = mine ? stage ?? 0 : 0;
  const changes = wants.data || Boolean(wants.code);
  const merged = (wants.data && trained === "") || reached >= 4;
  const waiting = changes && !merged;
  // After a change, only the merged version itself running counts; an older one still answering does not.
  const current = !changes || (wants.data && trained === "") || (mine && stage === 5);
  const running = wants.kubernetes
    ? cluster.state === "HEALTHY" && (!changes || (Boolean(mergeSha) && cluster.commit === mergeSha))
    : app.state === "HEALTHY" && (!wants.terraform || app.terraform) && current;
  // Alerts watch the app run in Docker or by Terraform. They cannot see inside the cluster yet.
  const watched = !wants.kubernetes && alerting && (!wants.code || !wants.run || running);

  const steps: { title: string; done: boolean; body: ReactNode }[] = [];
  if (wants.data) {
    steps.push({ title: "Track the data and train", done: trained !== undefined, body: <DataVersions base={base}
      project={project} conversation={conversation} onProposed={onProposed} onTrained={onTrained}
      autoStart={autoStart} onAutoStarted={onAutoStarted} /> });
    steps.push({ title: "Open and merge the pull request", done: merged, body: <p className="muted">
      {trained === "" ? "The code already has this model, so there is nothing to merge."
        : "Review the changes under “Proposed file changes” below, then open and merge the pull request."}</p> });
  }
  if (wants.code) {
    steps.push(wants.chatbot
      ? { title: "Prepare the chatbot", done: mine, body: mine ? null : <PrepareChatbot base={base} project={project}
        conversation={conversation} request={request} onPrepared={(saved, at) => { onChatbot?.(saved, at); onProposed(); }} /> }
      : { title: "Prepare the change", done: mine, body: <p className="muted">
        Approve the plan when it appears below. The exact file changes come next.</p> });
    steps.push({ title: "Open the pull request", done: reached >= 3, body: <p className="muted">
      Check the changes under “Proposed file changes”, then open the pull request.</p> });
    if (wants.chatbot) steps.push({ title: "Type its keys", done: keys?.length === 0,
      body: <AppSettings base={base} project={project} expect={CHATBOT_KEYS} onChange={setKeys} /> });
    steps.push({ title: "Merge it", done: merged, body: <p className="muted">
      Only you merge. Press “Merge pull request” under “Proposed file changes”.</p> });
  }
  if (wants.run && wants.kubernetes) steps.push({ title: "Run it on Kubernetes", done: running,
    body: waiting ? <p className="muted">You can deploy it here after the merge.</p>
      : <KubernetesApp base={base} project={project} onState={(state, commit) => setCluster({ state, commit })} /> });
  else if (wants.run) steps.push({ title: wants.terraform ? "Run it with Terraform" : "Run it", done: running,
    body: <AppRun key={merged ? "after" : "before"} base={base} project={project} branch="" ask={!wants.terraform && !waiting}
      terraform={wants.terraform} quiet={waiting ? "You can run it here after the merge." : ""}
      nextStep={changes && merged && !running ? "Run the merged change" : undefined}
      onState={(state, commit, terraform) => setApp({ state, commit, terraform })} /> });
  if (wants.chatbot) steps.push({ title: "Ask it a real question", done: running && Boolean(app.commit) && answered === app.commit,
    body: <AskChatbot base={base} project={project} commit={running ? app.commit : ""} onAnswered={setAnswered} /> });
  if (wants.slack) steps.push({ title: "Watch it and tell you on Slack", done: watched,
    body: <>
      {wants.kubernetes && <p className="banner warn">Alerts cannot watch an app on Kubernetes yet, so this step stays open.</p>}
      <SlackAlerts base={base} project={project} onState={setAlerting} />
    </> });
  const now = steps.findIndex(step => !step.done);
  return <ol className="stack" data-testid="goal-steps" aria-label="Your steps" style={{ listStyle: "none", padding: 0, margin: 0 }}>
    {steps.map((step, index) => <li key={step.title} className={index === now ? "card stack turn-card" : "card stack"}>
      <strong>{step.done && <span aria-hidden="true">✓ </span>}Step {index + 1} of {steps.length}: {step.title}{" "}
        {step.done && <span className="pill">Done</span>}{index === now && <span className="pill warn">Now</span>}</strong>
      {/* Later code steps stay one line, so the card is short while you work on the first ones. */}
      {(!wants.code || index <= now || now < 0 || step.done) && step.body}
    </li>)}
  </ol>;
}
