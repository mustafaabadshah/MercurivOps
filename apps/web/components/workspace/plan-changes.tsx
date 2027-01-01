"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { appPhase, fromChange, isBroken, useAppStatus } from "../../lib/app-status";
import { failureMessage, load, post } from "../../lib/workspace-api";
import { AppRun } from "./app-run";
import { Modal } from "./modal";
import { TestCopy } from "./test-copy";

type ChangeProposal = {
  id: string; project_id: string; status: string; title: string; summary: string;
  repository: string; base_branch: string; target_branch: string; expires_at: number;
  outside_plan: string[]; changes_workflows: boolean; review_checked?: boolean; review_problems?: string[];
  overlaps?: { title: string; files: string[]; pull: number | null }[];
  files: { path: string; action: "create" | "modify"; diff: string }[];
  pull: { number: number; url: string; verified: boolean } | null;
  steps?: string[]; commit?: string | null; merged?: boolean; merge_sha?: string | null; created_at?: number;
  tests?: { state: string; detail: string; weak?: string } | null;
};
type Check = { verdict: string; reason: string };
type Approval = { plan_id: string; expires_at: number; expired: boolean };

const NEW_PLAN_REQUEST = "The approval for the last plan expired. Read the repository again and make a new plan for the same change.";
const SAVE_CHANGES_REQUEST = "No file changes were saved. The plan is approved, so save its exact edits now, for every file it names.";

const statusText: Record<string, string> = {
  PROPOSED: "Waiting for your approval. Nothing has been written to GitHub.",
  APPROVED: "Approved, but the pull request is not open yet.",
  EXECUTING: "Opening the pull request on GitHub. This can take a minute or two; the branch and commit appear there first.",
  EXECUTED: "Pull request opened and checked on GitHub.",
  BLOCKED: "Blocked. The pull request was not confirmed.",
  RECONCILIATION_REQUIRED: "Opening the pull request was cut off before it was finished. You can prepare it again.",
  EXPIRED: "These changes expired. Ask for a new plan to continue.",
  DISMISSED: "Dismissed. No pull request was opened.",
};
const checkText: Record<string, string> = {
  VERIFIED: "Checks passed", FAILED: "Checks failed", PENDING: "Checks still running", NOT_RUN: "No checks have run",
  INCOMPLETE: "Checks incomplete", DRIFTED: "Pull request changed",
};

const testText: Record<string, string> = {
  RUNNING: "Tests: running on this computer, before anything goes to GitHub…",
  TESTS_PASSED: "Tests: passed with these changes.", TESTS_FAILED: "Tests: failed with these changes.",
  NOT_RUN: "Tests: not run.",
};

const openingSteps = [
  { key: "branch", done: "Branch created", doing: "Creating the branch", todo: "Create the branch" },
  { key: "commit", done: "Files added", doing: "Adding the files", todo: "Add the files" },
  { key: "pull", done: "Pull request opened", doing: "Opening the pull request", todo: "Open the pull request" },
];

/** Only steps the server has recorded get a tick. While work runs, the first unrecorded one is under way. */
function Progress({ done, running }: { done: string[]; running: boolean }) {
  const current = running ? openingSteps.find(step => !done.includes(step.key))?.key : undefined;
  return <ul aria-label="Progress" style={{ listStyle: "none", margin: 0, padding: 0 }}>
    {openingSteps.map(step => <li key={step.key} className={done.includes(step.key) ? undefined : "muted"}>
      {done.includes(step.key) ? `✓ ${step.done}` : step.key === current ? `… ${step.doing}` : `○ ${step.todo}`}</li>)}
  </ul>;
}

function Diff({ path, diff }: { path: string; diff: string }) {
  return <pre className="change-diff" tabIndex={0} aria-label={`Changes to ${path}`}>
    {/* Only the two header lines are dropped; every changed line must stay visible. */}
    {diff.split("\n").slice(2).map((line, index) =>
      <span key={index} className={line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : undefined}>
        {line.replace(/\r$/, "") + "\n"}</span>)}
  </pre>;
}

/** Exact file changes prepared for an approved plan. Opening the pull request is a second, separate approval. */
export function PlanChanges({ base, conversation, owner, busy, onRenew, panel, onStage, mergeAsk = 0, onMergeAsked, refresh = 0, runsElsewhere = false, planWaits = false }: {
  base: string; conversation: string; owner: boolean; busy: boolean; onRenew: (request: string) => void;
  panel: HTMLElement | null; onStage: (stage: number | null, latest?: string, merged?: string, madeAt?: number, mergeSha?: string) => void;
  refresh?: number; runsElsewhere?: boolean; planWaits?: boolean; mergeAsk?: number; onMergeAsked?: (answer: string) => void;
}) {
  const [everyLine, setEveryLine] = useState<Record<string, boolean>>({});
  const [approval, setApproval] = useState<Approval | null>(null);
  const [ranOut, setRanOut] = useState(false);
  const [items, setItems] = useState<ChangeProposal[]>([]);
  const [working, setWorking] = useState("");
  const [opening, setOpening] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [loadError, setLoadError] = useState("");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [checks, setChecks] = useState<Record<string, Check>>({});
  const [asking, setAsking] = useState("");
  const [merging, setMerging] = useState(false); // reading the checks must not look like merging
  const read = useCallback(async () => {
    const found = await load<{ proposals: ChangeProposal[]; approval?: Approval | null }>(
      `${base}/conversations/${encodeURIComponent(conversation)}/change-proposals`);
    setApproval(found.approval ?? null);
    return found.proposals ?? [];
  }, [base, conversation]);

  // The approval can run out while the chat is open.
  useEffect(() => {
    if (!approval) return;
    const timer = window.setTimeout(() => setRanOut(true), approval.expired ? 0 : Math.max(0, approval.expires_at * 1000 - Date.now()));
    return () => { window.clearTimeout(timer); setRanOut(false); };
  }, [approval]);

  useEffect(() => {
    if (busy) return;
    let current = true;
    read().then(found => { if (current) { setItems(found); setLoadError(""); } })
      .catch(failure => { if (current) setLoadError(failureMessage(failure)); });
    return () => { current = false; };
  }, [busy, read, refresh]);

  // A restart or crash can cut the opening off before the result is saved, so ask the server to look on GitHub.
  const reconcile = useCallback(async (item: ChangeProposal) => {
    const url = `${base}/projects/${encodeURIComponent(item.project_id)}/github/proposals/${encodeURIComponent(item.id)}`;
    const found = await post<{ status: string; reason: string }>(`${url}/reconcile`, {});
    setNotes(all => ({ ...all, [item.id]: found.reason }));
  }, [base]);
  // Once per stuck item: each look reads GitHub. The button repeats it.
  const looked = useRef(new Set<string>());
  const unfinishedHere = useRef(new Set<string>());
  useEffect(() => {
    if (!owner || working) return;
    for (const item of items) {
      if (item.status !== "EXECUTING" || looked.current.has(item.id)) continue;
      looked.current.add(item.id);
      reconcile(item).then(read).then(setItems).catch(() => { /* the button reports failures */ });
    }
  }, [items, owner, working, reconcile, read]);

  // The tests run once for each new change, so a failure is seen before a pull request is opened.
  const tested = useRef(new Set<string>());
  const [testNotes, setTestNotes] = useState<Record<string, string>>({});
  const runTests = useCallback(async (item: ChangeProposal) => {
    tested.current.add(item.id);
    setTestNotes(all => ({ ...all, [item.id]: "" }));
    try {
      await post(`${base}/projects/${encodeURIComponent(item.project_id)}/app-run/tests/change`, { proposal: item.id });
      setItems(await read());
    } catch (failure) { setTestNotes(all => ({ ...all, [item.id]: failureMessage(failure) })); }
  }, [base, read]);
  useEffect(() => {
    if (!owner || busy) return;
    const item = items.filter(one => one.status !== "DISMISSED" && one.status !== "EXPIRED").at(-1);
    if (item?.status === "PROPOSED" && !item.tests && !tested.current.has(item.id)) void runTests(item);
  }, [items, owner, busy, runTests]);

  // While a pull request is being opened, here, in another tab or before a reload, follow its steps and outcome.
  const following = Boolean(opening) || (!working && items.some(item => item.status === "EXECUTING"
    || (item.status === "PROPOSED" && item.tests?.state === "RUNNING")));
  useEffect(() => {
    if (!following) return;
    let current = true;
    const timer = window.setInterval(() => {
      read().then(found => { if (current) { setItems(found); setLoadError(""); } })
        .catch(failure => { if (current) setLoadError(failureMessage(failure)); });
    }, 3000);
    return () => { current = false; window.clearInterval(timer); };
  }, [following, read]);

  async function act(item: ChangeProposal, action: (url: string) => Promise<void>) {
    if (working) return;
    setWorking(item.id);
    setErrors(all => ({ ...all, [item.id]: "" }));
    const url = `${base}/projects/${encodeURIComponent(item.project_id)}/github/proposals/${encodeURIComponent(item.id)}`;
    try { await action(url); }
    catch (failure) { setErrors(all => ({ ...all, [item.id]: failureMessage(failure) })); }
    finally {
      try { setItems(await read()); } catch (failure) { setLoadError(failureMessage(failure)); }
      setWorking(""); setOpening("");
    }
  }

  const openPull = (item: ChangeProposal) => act(item, async url => {
    setOpening(item.id);
    if (item.status === "PROPOSED") await post(`${url}/approve`, {});
    await post(`${url}/execute`, {
      // One fixed id per proposal: a repeated click can never open a second pull request.
      operation_id: `op_chat_${item.id.slice(-12)}`,
      commit_message: item.title, pr_title: item.title,
      pr_body: `${item.summary}\n\nPrepared in MercurivOps from an approved plan. The exact changes were approved by a workspace owner.`,
    });
  });
  const dismiss = (item: ChangeProposal) => act(item, async url => { await post(`${url}/dismiss`, {}); });
  const lookOnGitHub = (item: ChangeProposal) => act(item, () => reconcile(item));
  const checkCi = (item: ChangeProposal) => act(item, async url => {
    const result = await load<Check>(`${url}/verification`);
    setChecks(all => ({ ...all, [item.id]: result }));
  });

  // Redone on the newest code when other work was merged first. It comes back as changes to approve.
  const updateBase = (item: ChangeProposal) => act(item, async url => { await post(`${url}/update`, {}); });

  // The popup shows the checks as they are now; the server checks them again before merging.
  const askMerge = (item: ChangeProposal) => { setAsking(item.id); void checkCi(item); };
  const merge = (item: ChangeProposal) => { setMerging(true); return act(item, async url => {
    await post(`${url}/merge`, { head_sha: item.commit });
    setAsking("");
  }).finally(() => setMerging(false)); };

  // A pull request may have been merged on GitHub itself; look once, so it is not offered again.
  const mergeLooked = useRef(new Set<string>());
  useEffect(() => {
    if (!owner) return;
    for (const item of items) {
      if (item.status !== "EXECUTED" || item.merged || mergeLooked.current.has(item.id)) continue;
      mergeLooked.current.add(item.id);
      post<{ merged: boolean }>(`${base}/projects/${encodeURIComponent(item.project_id)}/github/proposals/${encodeURIComponent(item.id)}/merge-state`, {})
        .then(found => found.merged ? read().then(setItems) : undefined).catch(() => { /* the merge button still checks */ });
    }
  }, [items, owner, base, read]);

  // "merge it" in chat opens the same popup the button does.
  const mergeAsked = useRef(mergeAsk);
  useEffect(() => {
    if (mergeAsk === mergeAsked.current || !items.length) return;
    mergeAsked.current = mergeAsk;
    const item = [...items].reverse().find(one => one.status === "EXECUTED" && !one.merged && one.commit);
    if (item) askMerge(item);
    onMergeAsked?.(item ? "Check the popup, then press Merge." : "There is nothing in this chat waiting to be merged.");
  });

  const opened = items.find(item => item.status === "EXECUTED");
  // The same reading the side panel and the problem card show.
  const { status: app } = useAppStatus(owner && opened
    ? `${base}/projects/${encodeURIComponent(opened.project_id)}/app-run` : null);
  const phase = app ? appPhase(app) : null;
  const runningCommit = app?.state === "HEALTHY" ? app.commit ?? "" : "";
  const merged = items.flatMap(item => item.merged && item.merge_sha ? [item.merge_sha] : []).join(" ");
  // When this chat's own change is the broken one, the problem card is the one place to act.
  const problem = Boolean(phase && isBroken(phase) && app?.incident && fromChange(app.commit, merged.split(" ")));
  // The newest change still in play decides where the progress bar stands; a closed or expired one does not.
  const current = items.filter(item => item.status !== "DISMISSED" && item.status !== "EXPIRED").at(-1);
  const latest = current?.status;
  // An older version still answering is not this change running.
  const appRunning = Boolean(runningCommit && runningCommit.startsWith(current?.merge_sha ?? ""));
  const stage = !latest ? null : latest === "PROPOSED" ? 1 : latest !== "EXECUTED" ? 2
    : !current?.merged ? 3 : appRunning ? 5 : 4;
  const latestId = current?.id;
  const madeAt = current?.created_at ?? 0;
  const mergeSha = current?.merge_sha ?? "";
  // Merged and not yet the version answering: running it is this chat's next step.
  // A version that already failed is not offered again; the run card stays under "Your app".
  const toRun = Boolean(owner && current?.merged && !appRunning && !problem && !fromChange(app?.failed_commit, [mergeSha]));
  useEffect(() => { onStage(stage, latestId, merged, madeAt, mergeSha); }, [stage, latestId, merged, madeAt, mergeSha, onStage]);
  useEffect(() => () => onStage(null), [onStage]);

  const expired = Boolean(approval && ranOut);
  // Seen live: the model stopped before it saved them, and nothing was left to press.
  const unprepared = Boolean(owner && approval && !approval.expired && !ranOut && !busy && !planWaits);
  if (!items.length && !loadError && !expired && !unprepared) return null;
  return <section className="card stack" aria-label="Proposed file changes" data-testid="plan-changes">
    <strong>Proposed file changes</strong>
    {expired && <>
      <p className="banner warn" role="alert">{items.at(-1)?.status === "EXPIRED"
        ? "These changes expired before a pull request was opened."
        : "Your plan approval expired before the changes were ready."}</p>
      {owner && <div className="row"><button type="button" className="primary" disabled={busy}
        onClick={() => onRenew(NEW_PLAN_REQUEST)}>Make a new plan</button></div>}
    </>}
    {unprepared && <>
      <p className="banner warn" role="alert">You approved the plan, but its changes are not prepared yet.</p>
      <div className="row"><button type="button" className="primary" onClick={() => onRenew(SAVE_CHANGES_REQUEST)}>Prepare the changes</button></div>
    </>}
    {loadError && <div className="error" role="alert">Could not load the file changes. {loadError}</div>}
    {items.map(item => {
      const waiting = item.status === "PROPOSED" || item.status === "APPROVED";
      const showAll = everyLine[item.id] ?? Boolean(item.review_problems?.length);
      const card = <article key={item.id} className={waiting ? "stack turn-card" : "stack"} aria-label={item.title}
        data-next-review={waiting || undefined} tabIndex={waiting ? -1 : undefined}>
        {waiting && !planWaits && <span className="turn-label">Your turn: check the changes</span>}
        <h3>{item.title}</h3>
        {item.summary && <p>{item.summary}</p>}
        <p role="status">{statusText[opening === item.id ? "EXECUTING" : item.status] ?? item.status}</p>
        {(opening === item.id || item.status === "EXECUTING" || item.status === "RECONCILIATION_REQUIRED") &&
          <Progress done={item.steps ?? []} running={opening === item.id || item.status === "EXECUTING"} />}
        <div className="change-files">
          {item.files.map(file => {
            const changed = file.diff.split("\n").slice(2);
            const added = changed.filter(line => line.startsWith("+")).length;
            const removed = changed.filter(line => line.startsWith("-")).length;
            return <details key={`${file.path}:${showAll}`} open={showAll || undefined} data-review>
              <summary>{file.action === "create" ? "New file" : "Edit"} <code>{file.path}</code>
                {item.outside_plan.includes(file.path) && <span className="pill warn">Not named in the plan</span>}
                <small className="line-counts"><span className="count-plus">+{added}</span> <span className="count-minus">−{removed}</span></small></summary>
              <Diff path={file.path} diff={file.diff} />
            </details>;
          })}
        </div>
        {waiting && (item.review_problems?.length
          ? <div className="banner warn" role="alert">The automatic check found possible problems. Read these lines before approving.
            <ul>{item.review_problems.map(problem => <li key={problem}>{problem}</li>)}</ul></div>
          : <p className="muted">{item.review_checked
            ? "A second automatic check found no problems. It can miss things, so read the changed lines."
            : "These changes were not checked automatically. Read the changed lines."}</p>)}
        {waiting && (item.tests || testNotes[item.id]) && <div role="status"
          className={item.tests?.state === "TESTS_FAILED" ? "banner warn" : "muted"} data-testid="change-tests">
          {item.tests ? testText[item.tests.state] ?? item.tests.state : `Tests: not run. ${testNotes[item.id]}`}
          {item.tests?.state === "NOT_RUN" && ` ${item.tests.detail}`}
          {item.tests?.weak && ` But ${item.tests.weak}`}
          {item.tests?.state === "TESTS_FAILED" && <details><summary>See what failed</summary>
            <pre className="change-diff" tabIndex={0} aria-label="Test output">{item.tests.detail}</pre></details>}
          {!item.tests && owner && <> <button type="button" className="ghost" disabled={busy}
            onClick={() => void runTests(item)}>Run the tests</button></>}
        </div>}
        {/* One line for all of them: a banner each buried the changes themselves. */}
        {waiting && Boolean(item.overlaps?.length) && <div className="banner warn">
          <p>Other chats also changed {Array.from(new Set(item.overlaps!.flatMap(other => other.files))).join(", ")}.
            If one of those is not merged yet, the two may clash.</p>
          <details><summary>{item.overlaps!.length === 1 ? "See the other change" : `See the ${item.overlaps!.length} other changes`}</summary>
            <ul>{item.overlaps!.map(other => <li key={`${other.title}-${other.pull}`}>
              {other.title}{other.pull ? `, pull request ${other.pull}` : ""}</li>)}</ul></details>
        </div>}
        {waiting && planWaits && <p className="banner warn">A newer plan waits above. If it corrects these changes, approve it and dismiss these.</p>}
        {item.changes_workflows && <p className="banner warn">This changes GitHub Actions workflows, which run code in your repository.</p>}
        <small className="muted">{item.repository}: <code>{item.target_branch}</code> into <code>{item.base_branch}</code></small>
        {errors[item.id] && <div className="error" role="alert">{errors[item.id]}</div>}
        <div className="row">
          {/* The two dead ends of an open pull request lead back into the chat, where a new plan is approved. */}
          {owner && errors[item.id]?.startsWith("Both changed the same lines") && <button type="button" className="primary" disabled={busy}
            onClick={() => onRenew(`${item.base_branch} has changed. Read the repository again and make a new plan for this change on the latest code: ${item.title}. ${item.summary}`)}>
            Make this change again</button>}
          {owner && !item.merged && checks[item.id]?.verdict === "FAILED" && <button type="button" className="primary" disabled={busy}
            onClick={() => onRenew(`The checks on pull request ${item.pull?.number} failed: ${checks[item.id].reason} Read the repository again and make a new plan for the same change so the checks pass: ${item.title}. ${item.summary}`)}>
            Ask for a fix</button>}
          {owner && waiting && item.tests?.state === "TESTS_FAILED" && <button type="button" className="primary" disabled={busy || Boolean(working)}
            data-next-step={item === current && !planWaits ? "The tests fail with these changes: ask for a fix" : undefined} data-next-action="See what failed"
            onClick={() => onRenew(`The project's tests fail with these changes:\n${item.tests!.detail.slice(-1500)}\nRead the repository again and make a new plan for the same change so the tests pass, without removing or weakening a test: ${item.title}. ${item.summary}`)}>
            Ask for a fix</button>}
          {waiting && (owner
            ? <button type="button" className={planWaits || item.tests?.state === "TESTS_FAILED" ? "ghost" : "primary"} data-next-step={item === current && !planWaits && item.tests?.state !== "TESTS_FAILED" ? "Check the changes, then open the pull request" : undefined}
              data-next-action="Review changes"
              disabled={busy || Boolean(working)} onClick={() => void openPull(item)}>
              {working === item.id ? "Opening…" : item.status === "APPROVED" ? "Open pull request" : "Approve & open pull request"}</button>
            : <span className="muted">A workspace owner must approve these changes.</span>)}
          {waiting && <button type="button" className="ghost" aria-pressed={showAll}
            onClick={() => setEveryLine(all => ({ ...all, [item.id]: !showAll }))}>{showAll ? "Hide lines" : "See every line"}</button>}
          {(waiting || item.status === "EXPIRED") && owner && <button type="button" className="ghost" disabled={busy || Boolean(working)}
            onClick={() => void dismiss(item)}>Dismiss</button>}
          {item.pull?.url.startsWith("https://") && <a href={item.pull.url} target="_blank" rel="noreferrer">
            View pull request {item.pull.number}{item.pull.verified ? "" : " (not confirmed)"}</a>}
          {owner && (item.status === "EXECUTING" || item.status === "RECONCILIATION_REQUIRED") && opening !== item.id &&
            <button type="button" className="ghost" disabled={Boolean(working)} onClick={() => void lookOnGitHub(item)}>
              {working === item.id ? "Checking…" : "Check GitHub again"}</button>}
          {owner && item.status === "RECONCILIATION_REQUIRED" && <button type="button" className="primary"
            disabled={busy || Boolean(working)} onClick={() => void updateBase(item)}>Prepare it again</button>}
          {notes[item.id] && item.status !== "EXECUTED" && <span role="status">{notes[item.id]}</span>}
          {item.status === "EXECUTED" && <button type="button" className="ghost" disabled={Boolean(working)}
            onClick={() => void checkCi(item)}>{working === item.id ? "Checking…" : "Check test results"}</button>}
          {item.status === "EXECUTED" && (item.merged
            ? <strong role="status">✓ Merged into {item.base_branch}</strong>
            : owner && item.commit && <button type="button" className="primary"
              data-next-step={item === current ? "Merge the pull request" : undefined}
              data-next-action="Review and merge" data-next-press
              disabled={busy || Boolean(working)} onClick={() => askMerge(item)}>Merge pull request</button>)}
          {item.status === "EXECUTED" && owner && !item.merged && <button type="button" className="ghost"
            disabled={busy || Boolean(working)} onClick={() => void updateBase(item)}>Update with latest {item.base_branch}</button>}
          {checks[item.id] && <span role="status">{checkText[checks[item.id].verdict] ?? checks[item.id].verdict}. {checks[item.id].reason}</span>}
        </div>
        {owner && item.status === "EXECUTED" && !item.merged && item.commit && item.pull && <TestCopy base={base} project={item.project_id} proposal={item.id} />}
        {asking === item.id && !item.merged && <Modal label="Merge pull request" onClose={() => setAsking("")}>
          <h3>Merge pull request {item.pull?.number}?</h3>
          <p><strong>{item.repository}</strong>: commit <code>{item.commit?.slice(0, 7)}</code> into <code>{item.base_branch}</code></p>
          <ul>{item.files.map(file => <li key={file.path}><code>{file.path}</code></li>)}</ul>
          <p role="status">{checks[item.id]
            ? `${checkText[checks[item.id].verdict] ?? checks[item.id].verdict}. ${checks[item.id].reason}` : "Reading the checks…"}</p>
          {errors[item.id] && <div className="error" role="alert">{errors[item.id]}</div>}
          <div className="row">
            <button type="button" className="primary" disabled={Boolean(working)} onClick={() => void merge(item)}>
              {merging ? "Merging…" : "Merge"}</button>
            <button type="button" className="ghost" onClick={() => setAsking("")}>Cancel</button>
          </div>
        </Modal>}
      </article>;
      // Changes the owner closed fold away, and can still be read.
      if (item.status === "DISMISSED") return <details key={item.id} className="finished-change">
        <summary>✕ Dismissed: {item.title}</summary>
        {card}
      </details>;
      // Work that was already finished takes one line; what finishes while it is watched stays open.
      // A pull request still waiting for your merge is not finished.
      if (item.status !== "EXECUTED" || (item.merged === false && item.pull)) unfinishedHere.current.add(item.id);
      return unfinishedHere.current.has(item.id) ? card
        : <details key={item.id} className="finished-change">
          <summary>✓ {item.title}{item.pull ? ` · pull request ${item.pull.number}` : ""}</summary>
          {card}
        </details>;
    })}
    {/* Every action for the running app is in "Your app". While the chat has its own run card open, that one is used. */}
    {owner && opened && panel && createPortal(<>
      {/* A box for each merged change, not for each restart of the app: a new box would forget what it was saying. */}
      {!runsElsewhere && <AppRun key={`${opened.project_id}:${current?.merged ? current.id : ""}`} base={base} project={opened.project_id}
        branch={opened.base_branch} ask={toRun} nextStep={toRun ? "Run the merged change" : undefined} />}
      <details className="put-online"><summary>Put it online</summary>
        <AppRun key={`${opened.project_id}:true`} base={base} project={opened.project_id} branch={opened.base_branch} server />
      </details>
    </>, panel)}
  </section>;
}
