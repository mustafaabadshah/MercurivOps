"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AUTO_TRIES, AutoChange, AutoMemory, AutoSeen, nextAuto } from "../../lib/auto-steps";
import { failureMessage, load, post, WorkspaceApiError } from "../../lib/workspace-api";
import { Modal } from "./modal";

type Props = {
  base: string; project: string; conversation: string; busy: boolean; kubernetes: boolean;
  plan: { id: string; ready: boolean } | null;
  approvePlan: () => Promise<unknown>;
  ask: (request: string) => Promise<unknown>;
  onChanged: () => void;
};
type Saved = { on: boolean; memory: AutoMemory; why?: string };
type Kube = { state: string; detail: string; url: string; commit?: string; plan: { digest: string; commit: string } | null };
type Terraform = { state: string; detail: string; plan: { id: string; digest: string; commit: string; replaces: boolean; remove: boolean } | null };
type Running = { state: string; commit: string; detail: string; terraform?: boolean };

const key = (conversation: string) => `mercurivops.auto.${conversation || "new"}`;
const read = (conversation: string): Saved | null => {
  try { return JSON.parse(window.localStorage.getItem(key(conversation)) ?? "null"); } catch { return null; }
};
const keep = (conversation: string, saved: Saved) => {
  try { window.localStorage.setItem(key(conversation), JSON.stringify(saved)); } catch { /* lasts until reload */ }
};

/** Presses the approvals for you, one at a time, while this chat is open. It never merges. */
export function AutoApprove(props: Props) {
  const [on, setOn] = useState(false);
  const [asking, setAsking] = useState(false);
  const [say, setSay] = useState("");
  const [ended, setEnded] = useState("");
  const latest = useRef(props);
  latest.current = props;
  const live = useRef(false);
  const stopped = useRef(""); // why it switched itself off, kept so a reload can still say it
  const memory = useRef<AutoMemory>({ tries: 0 });
  const running = useRef(false);
  const failures = useRef(0);
  const keys = useRef({ at: 0, missing: [] as string[] });
  const looked = useRef({ checks: 0, merge: 0, verdict: null as AutoSeen["checks"], id: "" });

  const save = useCallback(() => keep(latest.current.conversation,
    { on: live.current, memory: memory.current, why: stopped.current }), []);
  const record = useCallback((conversation: string, value: boolean) => {
    if (conversation) void post(`${latest.current.base}/conversations/${encodeURIComponent(conversation)}/auto-approve`,
      { on: value }).catch(() => { /* each approval is still marked */ });
  }, []);
  const turn = useCallback((value: boolean, why = "") => {
    live.current = value; stopped.current = why; setOn(value); setEnded(why); setSay("");
    if (value) { memory.current = { tries: 0 }; failures.current = 0; }
    save();
    record(latest.current.conversation, value);
  }, [save, record]);

  // Each chat keeps its own switch. A new chat gets its id after the first reply, and keeps the switch.
  const shown = useRef(props.conversation);
  useEffect(() => {
    const conversation = props.conversation;
    const started = !shown.current && conversation && live.current;
    shown.current = conversation;
    if (started) { save(); record(conversation, true); window.localStorage.removeItem(key("")); return; }
    const saved = conversation ? read(conversation) : null;
    live.current = Boolean(saved?.on); memory.current = saved?.memory ?? { tries: 0 }; stopped.current = saved?.why ?? "";
    setOn(live.current); setSay(""); setEnded(stopped.current);
  }, [props.conversation, save, record]);

  const tick = useCallback(async () => {
    if (!live.current || running.current) return;
    running.current = true;
    const now = Date.now();
    const { base, project, conversation, busy, plan, kubernetes } = latest.current;
    const root = `${base}/projects/${encodeURIComponent(project)}`;
    const notes = memory.current;
    try {
      const seen: AutoSeen = { now, busy, plan, change: null, checks: null, tests: null, app: null, slack: null };
      if (!busy && conversation) {
        const found = await load<{ proposals: AutoChange[] }>(`${base}/conversations/${encodeURIComponent(conversation)}/change-proposals`);
        const change = (found.proposals ?? []).filter(item => item.status !== "DISMISSED").at(-1) ?? null;
        seen.change = change;
        if (notes.after !== undefined && (change?.id ?? "") !== notes.after) { delete notes.after; delete notes.again; }
        if (change?.status === "EXECUTED" && !change.merged) {
          if (notes.seen?.id !== change.id) notes.seen = { id: change.id, at: now };
          if (looked.current.id !== change.id) looked.current = { checks: 0, merge: now, verdict: null, id: change.id };
          const one = `${root}/github/proposals/${encodeURIComponent(change.id)}`;
          // Merging can happen on GitHub too, so it is asked about now and then.
          if (now - looked.current.merge > 30_000) {
            looked.current.merge = now;
            await post(`${one}/merge-state`).then(() => latest.current.onChanged()).catch(() => undefined);
          }
          if (now - looked.current.checks > 15_000) {
            looked.current.checks = now;
            looked.current.verdict = await load<{ verdict: string; reason: string }>(`${one}/verification`)
              .catch(() => looked.current.verdict);
          }
          seen.checks = looked.current.verdict;
          if (seen.checks?.verdict === "FAILED") seen.tests = await load<NonNullable<AutoSeen["tests"]>>(`${root}/app-run/tests`);
        }
        if (change?.merged) {
          if (kubernetes) {
            const cluster = await load<Kube>(`${root}/app-run/kubernetes`);
            seen.app = { state: cluster.state === "WORKING" ? "WORKING" : cluster.url ? "HEALTHY" : cluster.state || "NOT_RUNNING",
              commit: cluster.commit ?? "", detail: cluster.detail };
          } else {
            const running = await load<Running>(`${root}/app-run`);
            // Terraform keeps its own result, so why it failed is read from it.
            seen.app = running.terraform && running.state !== "BUILDING"
              ? { ...running, detail: (await load<Terraform>(`${root}/app-run/terraform`)).detail } : running;
          }
          // Read from GitHub only when the merged version is not the one answering yet.
          if (notes.ran !== change.merge_sha && !(seen.app.state === "HEALTHY" && seen.app.commit.startsWith(change.merge_sha ?? "-"))) {
            if (now - keys.current.at > 15_000) {
              keys.current = { at: now, missing: (await load<{ missing: string[] }>(`${root}/settings/needed`)
                .catch(() => ({ missing: [] }))).missing };
            }
            seen.missing = keys.current.missing;
          }
          const slack = await load<{ state: string; on: boolean }>(`${root}/slack`).catch(() => null);
          seen.slack = slack && { connected: slack.state !== "NOT_CONNECTED", on: slack.on };
        }
      }
      const step = nextAuto(seen, notes);
      if (!live.current || latest.current.conversation !== conversation) return;
      setSay(step.say);
      const change = seen.change;
      if (step.do === "stop") turn(false, step.say);
      else if (step.do === "done") { if (notes.worked) turn(false, step.say); }
      else if (step.do === "approve-plan") {
        notes.after = change?.id ?? ""; notes.worked = true; save();
        await latest.current.approvePlan();
      } else if (step.do === "test-change" && change) {
        await post(`${root}/app-run/tests/change?auto=1`, { proposal: change.id });
        latest.current.onChanged();
      } else if (step.do === "open" && change) {
        notes.worked = true;
        const one = `${root}/github/proposals/${encodeURIComponent(change.id)}`;
        if (change.status === "PROPOSED") await post(`${one}/approve?auto=1`, {});
        latest.current.onChanged();
        await post(`${one}/execute?auto=1`, {
          // The same fixed id the button uses, so the two can never open two pull requests.
          operation_id: `op_chat_${change.id.slice(-12)}`, commit_message: change.title, pr_title: change.title,
          pr_body: "Prepared in MercurivOps from a plan approved by Auto-approve. Nobody has merged it.",
        });
        latest.current.onChanged();
      } else if (step.do === "test") {
        await post(`${root}/app-run/tests?auto=1`, { commit: step.commit });
      } else if (step.do === "fix" && change) {
        notes.tries += 1; notes.after = change.id; notes.worked = true; save();
        setSay(`Asking for a fix (${notes.tries} of ${AUTO_TRIES}).`);
        await latest.current.ask(step.request);
      } else if (step.do === "again") {
        notes.again = true; save();
        await latest.current.ask(step.request);
      } else if (step.do === "run") {
        notes.worked = true;
        const next = await load<{ commit: string; has_dockerfile: boolean }>(`${root}/app-run/preview`);
        const started = () => { notes.ran = step.commit; notes.ranCommit = next.commit; };
        const terraform = !kubernetes && (await load<Running>(`${root}/app-run`)).terraform;
        if (!next.has_dockerfile) turn(false, "This version has no Dockerfile, so it cannot run.");
        else if (kubernetes || terraform) {
          // These two make a plan first, and only that exact plan is applied.
          const tool = kubernetes ? "kubernetes" : "terraform";
          const found = await load<Kube & Terraform>(`${root}/app-run/${tool}`);
          const plan = found.plan as { id?: string; digest: string; commit: string; replaces?: boolean; remove?: boolean } | null;
          if (plan && plan.commit === next.commit && !plan.remove) {
            await post(`${root}/app-run/${tool}/apply?auto=1`, kubernetes ? { digest: plan.digest }
              : { proposal: plan.id, digest: plan.digest, replaces: plan.replaces });
            started();
          } else if (notes.planned === step.commit) {
            turn(false, found.detail || "The plan for running it could not be made. Look at the card.");
          } else {
            await post(`${root}/app-run/${tool}/plan?auto=1`, { commit: next.commit });
            notes.planned = step.commit;
          }
        } else {
          await post(`${root}/app-run/run?auto=1`, { commit: next.commit, create: true }); // with the database it asks for
          started();
        }
      } else if (step.do === "alerts") {
        await post(`${root}/slack/alerts?auto=1`, { on: true });
      }
      failures.current = 0;
    } catch (failure) {
      // A busy builder or an unreachable server is only a wait. A refusal three times in a row ends it.
      if (failure instanceof WorkspaceApiError && !failure.message.includes("being built")) failures.current += 1;
      setSay(failure instanceof WorkspaceApiError ? failure.message : "Can't reach MercurivOps. Trying again.");
      if (failures.current >= 3) turn(false, failureMessage(failure));
    } finally {
      running.current = false;
      save();
    }
  }, [turn, save]);

  useEffect(() => {
    if (!on) return;
    void tick();
    const timer = window.setInterval(() => void tick(), 4000);
    return () => window.clearInterval(timer);
  }, [on, tick]);

  return <div className="row auto-approve" data-testid="auto-approve">
    <button type="button" className={on ? "primary" : "ghost"} aria-pressed={on}
      onClick={() => on ? turn(false) : setAsking(true)}>{on ? "Stop Auto-approve" : "Auto-approve"}</button>
    {on && <span role="status">{say || "On."}</span>}
    {!on && ended && <span role="status">{ended}</span>}
    {asking && <Modal label="Turn on Auto-approve" onClose={() => setAsking(false)}>
      <h3>Turn on Auto-approve?</h3>
      <p>For this chat, MercurivOps will:</p>
      <ul>
        <li>approve each plan, run your tests on the change in a container with no network on this computer, and open its
          pull request</li>
        <li>wait for the GitHub checks. If a test or a check fails, ask for a fix, at most {AUTO_TRIES} times</li>
        <li>after you merge, run the new version here in place of the old one (with Terraform or Kubernetes where you use
          them), and turn on Slack alerts</li>
      </ul>
      <p>It runs code you have not read. It <strong>never merges</strong>, and leaves workflow changes and files outside
        the plan to you. It works only while this chat is open.</p>
      <div className="row">
        <button type="button" className="primary" onClick={() => { setAsking(false); turn(true); }}>Turn on</button>
        <button type="button" className="ghost" onClick={() => setAsking(false)}>Cancel</button>
      </div>
    </Modal>}
  </div>;
}
