/** What Auto-approve does next, decided only from what the records show. It never merges. */

export const AUTO_TRIES = 3;
const START_CHECKS = 120_000; // GitHub can take a minute or two to list a new check
const WAIT_CHECKS = 20 * 60_000;

export type AutoChange = {
  id: string; status: string; title: string; commit?: string | null; merged?: boolean; merge_sha?: string | null;
  changes_workflows?: boolean; outside_plan?: string[]; review_problems?: string[]; pull?: { number: number } | null;
  /** The project's own tests on this change, before it goes to GitHub. */
  tests?: { state: string; detail: string; weak?: string } | null;
};
export type AutoMemory = {
  tries: number;
  /** New file changes were asked for after this change; "" when there was none. */
  after?: string;
  /** Asked once more, because an answer ended without saving any file changes. */
  again?: boolean;
  /** The merged version Auto already started once, and the exact commit it started. */
  ran?: string;
  ranCommit?: string;
  /** The merged version Auto asked for a plan for, where Terraform or Kubernetes needs one first. */
  planned?: string;
  /** When the open pull request was first seen. */
  seen?: { id: string; at: number };
  /** Auto pressed something, so "all done" ends it. */
  worked?: boolean;
};
export type AutoSeen = {
  now: number; busy: boolean;
  plan: { id: string; ready: boolean } | null;
  change: AutoChange | null;
  checks: { verdict: string; reason: string } | null;
  tests: { state: string; detail: string; commit: string } | null;
  app: { state: string; commit: string; detail: string } | null;
  slack: { connected: boolean; on: boolean } | null;
  /** Names of keys the merged code asks for that the owner has not typed yet. */
  missing?: string[];
};
export type AutoStep =
  | { do: "wait" | "you" | "stop" | "done"; say: string }
  | { do: "approve-plan" | "test-change" | "open" | "alerts"; say: string }
  | { do: "test" | "run"; commit: string; say: string }
  | { do: "fix" | "again"; request: string; say: string };

const fix = (change: AutoChange, problem: string): AutoStep => ({
  do: "fix", say: "Asking for a fix.",
  request: `${problem} Read the repository again and make a new plan for the same change, with every part of it, so this is fixed: ${change.title}.`,
});

export function nextAuto(seen: AutoSeen, memory: AutoMemory): AutoStep {
  if (seen.busy) return { do: "wait", say: "Working…" };
  if (seen.plan) return seen.plan.ready ? { do: "approve-plan", say: "Plan approved. Preparing the exact changes…" }
    : { do: "wait", say: "Waiting for the plan to be saved." };
  const change = seen.change;
  if (memory.after !== undefined && (change?.id ?? "") === memory.after) {
    // Seen live: the model wrote "Saving the edits now:" and ended there.
    return memory.again ? { do: "stop", say: "No new file changes were prepared. Read the last reply." }
      : { do: "again", say: "Nothing was saved. Asking once more.",
        request: "No file changes were saved. If the plan is approved, save its exact edits now. If not, make the plan." };
  }
  if (!change) return { do: "wait", say: "Ask for a change and I'll carry on from there." };
  const more = memory.tries < AUTO_TRIES;
  if (change.status === "PROPOSED" || change.status === "APPROVED") {
    if (change.changes_workflows) return { do: "you", say: "This changes GitHub workflows. Read it and open the pull request yourself." };
    if (change.outside_plan?.length) return { do: "you", say: `It changes files the plan did not name (${change.outside_plan.join(", ")}). Read them and open the pull request yourself.` };
    if (change.review_problems?.length) return more
      ? fix(change, `The automatic check found problems: ${change.review_problems.join(" ")}`)
      : { do: "you", say: "The automatic check still finds problems. Read the lines before opening." };
    if (!change.tests) return { do: "test-change", say: "Running your tests on this change first." };
    if (change.tests.state === "RUNNING") return { do: "wait", say: "Running your tests on this change…" };
    if (change.tests.state === "TESTS_FAILED") return more
      ? fix(change, `The project's tests fail with these changes:\n${change.tests.detail.slice(-1500)}\nNever remove or weaken a test to make it pass.\n`)
      : { do: "you", say: "The tests still fail. Read the changes before opening." };
    // Asked for once only: a change that keeps the behaviour has no test that could fail without it.
    if (change.tests.weak && memory.tries === 0) return fix(change, `${change.tests.weak} Make the test fail without the change.`);
    return { do: "open", say: "Opening the pull request. This can take a minute." };
  }
  if (change.status === "EXECUTING") return { do: "wait", say: "Opening the pull request…" };
  if (change.status !== "EXECUTED") return { do: "stop", say: "These changes cannot be opened. Read the note on them." };

  if (!change.merged) {
    const waited = memory.seen?.id === change.id ? seen.now - memory.seen.at : 0;
    const merge = `Press “Merge pull request”${change.pull ? ` for pull request ${change.pull.number}` : ""} when you're ready.`;
    if (!seen.checks) return { do: "wait", say: "Reading the checks…" };
    const { verdict, reason } = seen.checks;
    if (verdict === "VERIFIED") return { do: "you", say: `Checks passed. ${merge}` };
    if (verdict === "NOT_RUN") return waited < START_CHECKS ? { do: "wait", say: "Waiting for GitHub checks to start…" }
      : { do: "you", say: `No GitHub check ran, so nothing is proven. ${merge}` };
    if (verdict === "PENDING") return waited < WAIT_CHECKS ? { do: "wait", say: "GitHub checks are running…" }
      : { do: "stop", say: "The checks have run for 20 minutes. Look at them on GitHub." };
    if (verdict !== "FAILED") return { do: "you", say: `${reason} ${merge}` };
    if (!more) return { do: "stop", say: `Checks still fail after ${AUTO_TRIES} fixes. ${reason}` };
    const commit = change.commit ?? "";
    if (!seen.tests || seen.tests.commit !== commit || !seen.tests.state) {
      return { do: "test", commit, say: "A check failed. Running the tests on this computer to see why." };
    }
    if (seen.tests.state === "RUNNING") return { do: "wait", say: "Running the tests on this computer…" };
    const found = seen.tests.state === "TESTS_FAILED" ? `The tests fail here:\n${seen.tests.detail.slice(-1500)}`
      : seen.tests.state === "TESTS_PASSED" ? "The tests pass on this computer, so look at how the GitHub check is set up."
        : `The tests could not run here: ${seen.tests.detail.slice(-300)}`;
    return fix(change, `The checks on pull request ${change.pull?.number} failed: ${reason}\n${found}\n`);
  }

  const version = change.merge_sha ?? "";
  if (!seen.app) return { do: "wait", say: "Looking at the app…" };
  if (seen.app.state === "BUILDING" || seen.app.state === "WORKING") return { do: "wait", say: "Building and starting the app…" };
  // A later merge may sit on top, so the newer commit we started counts too. The old version still answering does not.
  const answering = seen.app.state === "HEALTHY" && Boolean(version)
    && (seen.app.commit.startsWith(version) || (memory.ran === version && seen.app.commit === memory.ranCommit));
  if (!answering) {
    if (seen.missing?.length) return { do: "you", say: `This app asks for ${seen.missing.join(", ")}. Type ${seen.missing.length === 1 ? "it" : "them"} in “Settings and keys”; I never add keys.` };
    if (memory.ran !== version) return { do: "run", commit: version, say: "Running the merged version." };
    return more ? fix(change, `After the merge the new version did not run: ${seen.app.detail || seen.app.state}`)
      : { do: "stop", say: `The new version still does not run. ${seen.app.detail}` };
  }
  if (seen.slack?.connected && !seen.slack.on) return { do: "alerts", say: "Turning alerts on." };
  return { do: "done", say: seen.slack && !seen.slack.connected
    ? "Finished: the new version started and answered. Connect Slack if you want alerts." : "Finished: the new version started and answered." };
}
