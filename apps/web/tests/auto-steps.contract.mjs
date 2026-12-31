import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const transpiled = ts.transpileModule(readFileSync(path.join(root, "lib/auto-steps.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { nextAuto } = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString("base64")}`);

const empty = { now: 1_000_000, busy: false, plan: null, change: null, checks: null, tests: null, app: null, slack: null };
const change = { id: "c1", status: "PROPOSED", title: "Version 2", commit: "a".repeat(40), pull: { number: 7 } };
const open = { ...change, status: "EXECUTED" };
const merged = { ...open, merged: true, merge_sha: "b".repeat(40) };
const act = (seen, memory = { tries: 0 }) => nextAuto({ ...empty, ...seen }, memory).do;

assert.equal(act({ busy: true, change }), "wait");
assert.equal(act({ plan: { id: "p", ready: true } }), "approve-plan");
// The project's own tests come before the pull request.
assert.equal(act({ change }), "test-change");
assert.equal(act({ change: { ...change, tests: { state: "RUNNING", detail: "" } } }), "wait");
assert.equal(act({ change: { ...change, tests: { state: "TESTS_FAILED", detail: "x" } } }), "fix");
assert.equal(act({ change: { ...change, tests: { state: "TESTS_FAILED", detail: "x" } } }, { tries: 3 }), "you");
const weak = { ...change, tests: { state: "TESTS_PASSED", detail: "", weak: "test_a.py also passes without the change." } };
assert.equal(act({ change: weak }), "fix");
assert.equal(nextAuto({ ...empty, change: weak }, { tries: 1 }).do, "open"); // asked for once only
for (const state of ["TESTS_PASSED", "NOT_RUN"]) assert.equal(act({ change: { ...change, tests: { state, detail: "" } } }), "open");
// What a person must read is left to the person.
assert.equal(act({ change: { ...change, changes_workflows: true } }), "you");
assert.equal(act({ change: { ...change, outside_plan: ["x.py"] } }), "you");
assert.equal(act({ change: { ...change, review_problems: ["typo"] } }), "fix");
// It never merges: passed, unrun or unreadable checks all end at the person.
for (const verdict of ["VERIFIED", "INCOMPLETE", "DRIFTED"]) assert.equal(act({ change: open, checks: { verdict, reason: "r" } }), "you");
assert.equal(act({ change: open, checks: { verdict: "NOT_RUN", reason: "r" } }, { tries: 0, seen: { id: "c1", at: 990_000 } }), "wait");
assert.equal(act({ change: open, checks: { verdict: "NOT_RUN", reason: "r" } }, { tries: 0, seen: { id: "c1", at: 0 } }), "you");

const failed = { change: open, checks: { verdict: "FAILED", reason: "\"test\" did not succeed." } };
assert.equal(act(failed), "test");
assert.equal(act({ ...failed, tests: { state: "RUNNING", detail: "", commit: open.commit } }), "wait");
const step = nextAuto({ ...empty, ...failed, tests: { state: "TESTS_FAILED", detail: "assert 2 == 1", commit: open.commit } }, { tries: 2 });
assert.ok(step.do === "fix" && step.request.includes("assert 2 == 1"));
assert.equal(act(failed, { tries: 3 }), "stop");
assert.equal(act({ change: open }, { tries: 0, after: "c1" }), "again"); // an answer that saved nothing is asked once more
assert.equal(act({ change: open }, { tries: 0, after: "c1", again: true }), "stop");

const stopped = { state: "NOT_RUNNING", commit: "", detail: "" };
const healthy = { state: "HEALTHY", commit: merged.merge_sha, detail: "" };
assert.equal(act({ change: merged, app: stopped }), "run");
// A key is typed by the owner, never by Auto-approve.
assert.equal(act({ change: merged, app: stopped, missing: ["OPENAI_API_KEY"] }), "you");
assert.equal(act({ change: merged, app: stopped }, { tries: 0, ran: merged.merge_sha }), "fix");
assert.equal(act({ change: merged, app: stopped }, { tries: 3, ran: merged.merge_sha }), "stop");
// The old version still answering is not the new one running.
const old = { state: "HEALTHY", commit: "e".repeat(40), detail: "" };
assert.equal(act({ change: merged, app: old }, { tries: 0, ran: merged.merge_sha, ranCommit: merged.merge_sha }), "fix");
// A newer merge on top of ours, which is what was started, counts.
assert.equal(act({ change: merged, app: old, slack: null }, { tries: 0, ran: merged.merge_sha, ranCommit: old.commit }), "done");
assert.equal(act({ change: merged, app: healthy, slack: { connected: true, on: false } }), "alerts");
assert.equal(act({ change: merged, app: healthy, slack: { connected: false, on: false } }), "done");
console.log("auto steps: ok");
