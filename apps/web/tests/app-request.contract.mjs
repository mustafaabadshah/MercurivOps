// Every question that was ever tested live still gets an answer, or the card that is meant for it. No model is asked.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const read = file => readFileSync(new URL(file, import.meta.url), "utf8");
const script = text => `data:text/javascript;base64,${Buffer.from(ts.transpileModule(text,
  { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText).toString("base64")}`;
const { appRequest, isVague } = await import(script(
  read("../lib/app-request.ts").replace("./goal-request", script(read("../lib/goal-request.ts")))));

const questions = JSON.parse(read("../../../docs/evaluations/chat_questions.json"));
assert.ok(questions.length >= 64);
for (const { id, question, card } of questions) {
  assert.equal(appRequest(question), card, `${id}: ${question}`);
  assert.equal(isVague(question), false, `${id}: ${question}`);
}
// What the chat's guide tells people to type opens the right card.
for (const [said, card] of [["deploy this app", "run"], ["stop my app", "stop"], ["merge it", "merge"], ["run it with Terraform", "terraform"],
  ["run it on Kubernetes", "helm"], ["show my data", "data"], ["fix it", null],
  ["show my database", "database"], ["back up my database", "database"], ["make a backup now", "database"], ["restore a backup", "database"], ["delete my database", "database"],
  ["is my database running?", "database"],
  ["show me the last logs of my app", "logs"], ["logs", "logs"], ["check the worker logs", "logs"], ["can you show me the error logs?", "logs"],
  ["try it first", "copy"], ["can you try this change before I merge it?", "copy"], ["test the pull request before merging", "copy"], ["start a test copy", "copy"], ["remove the test copy", "copy"],
  ["test it", null], ["try it again with less memory", null], ["add a test copy button to the page", null], ["add logs to app.py", null], ["show me the build logs", null], ["what is in the logs table", null], ["Get the pod logs", null], ["Save the chats in Postgres", null], ["remove Postgres from the app", null], ["add a worker that writes a daily summary", null]]) assert.equal(appRequest(said), card, said);
assert.equal(isVague("fix it"), true);
console.log(`app request: ${questions.length} questions ok`);
