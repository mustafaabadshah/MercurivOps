"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { failureMessage, load, post, WorkspaceApiError } from "../../lib/workspace-api";
import { Modal } from "./modal";

type Props = {
  base: string; conversation: string; kubernetes: boolean;
  /** The newest answer this page shows, and whether it is still working on one. */
  shownRun: string; busy: boolean;
  /** Shows an answer that the server asked for. */
  follow: () => void;
  onChanged: () => void;
};
type Job = { on: boolean; state: string; said: string; run: string };
const OFF: Job = { on: false, state: "OFF", said: "", run: "" };

/** The switch and what the job says. The server does the work (foundation/routes/auto_jobs.py), so the page can be closed. */
export function AutoApprove(props: Props) {
  const { conversation, base } = props;
  const [job, setJob] = useState<Job>(OFF);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState("");
  const latest = useRef(props);
  latest.current = props;
  const said = useRef("");
  const followed = useRef("");
  const early = useRef(false); // turned on in a new chat that is not saved yet
  const address = `${base}/conversations/${encodeURIComponent(conversation)}/auto-approve`;

  const show = useCallback((found: Job) => {
    setJob(found); setProblem("");
    if (found.said !== said.current) { said.current = found.said; latest.current.onChanged(); }
    const { busy, shownRun, follow } = latest.current;
    if (found.run && !busy && found.run !== shownRun && found.run !== followed.current) { followed.current = found.run; follow(); }
  }, []);
  const turn = useCallback(async (on: boolean) => {
    if (!latest.current.conversation) { early.current = on; setJob({ ...OFF, on }); return; }
    try { show(await post<Job>(address, { on, kubernetes: latest.current.kubernetes })); }
    catch (failure) { setProblem(failureMessage(failure)); }
  }, [address, show]);

  useEffect(() => {
    if (conversation && early.current) { early.current = false; void turn(true); return; }
    early.current = false; said.current = ""; setJob(OFF); setProblem("");
    if (!conversation) return;
    let current = true;
    load<Job>(address).then(found => { if (current) show(found); }).catch(() => { /* the switch shows as off */ });
    return () => { current = false; };
  }, [conversation, address, show, turn]);

  useEffect(() => {
    if (!job.on || !conversation) return;
    let current = true;
    const timer = window.setInterval(() => void load<Job>(address).then(found => { if (current) show(found); }).catch(failure => {
      if (current) setProblem(failure instanceof WorkspaceApiError ? failure.message : "Can't reach MercurivOps. Trying again.");
    }), 4000);
    return () => { current = false; window.clearInterval(timer); };
  }, [job.on, conversation, address, show]);

  return <div className="row auto-approve" data-testid="auto-approve">
    <button type="button" className={job.on ? "primary" : "ghost"} aria-pressed={job.on}
      onClick={() => job.on ? void turn(false) : setAsking(true)}>{job.on ? "Stop Auto-approve" : "Auto-approve"}</button>
    {(job.on || job.said || problem) && <span role="status">{problem || job.said || "On. You can close this page."}</span>}
    {asking && <Modal label="Turn on Auto-approve" onClose={() => setAsking(false)}>
      <h3>Turn on Auto-approve?</h3>
      <p>For this chat, MercurivOps will:</p>
      <ul>
        <li>approve each plan, run your tests on the change in a container with no network on this computer, and open its
          pull request</li>
        <li>wait for the GitHub checks. If a test or a check fails, ask for a fix, at most 3 times</li>
        <li>after you merge, run the new version here in place of the old one (with Terraform or Kubernetes where you use
          them), and turn on Slack alerts</li>
      </ul>
      <p>It runs code you have not read. It <strong>never merges</strong>, and leaves workflow changes and files outside
        the plan to you.</p>
      <p>You can close this page. It works while MercurivOps runs on this computer, and stops when you sign out or your
        sign-in ends after a day.</p>
      <div className="row">
        <button type="button" className="primary" onClick={() => { setAsking(false); void turn(true); }}>Turn on</button>
        <button type="button" className="ghost" onClick={() => setAsking(false)}>Cancel</button>
      </div>
    </Modal>}
  </div>;
}
