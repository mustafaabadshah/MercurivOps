import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import ts from "typescript";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const transpiled = ts.transpileModule(readFileSync(path.join(root, "lib/goal-request.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { asksForEdit, changeGoal, chatbotGoal, goalOf } = await import(`data:text/javascript;base64,${Buffer.from(transpiled).toString("base64")}`);

const whole = changeGoal("Make /version return 2, then merge, run it and tell me on Slack if it stops.");
assert.equal(whole.head, "Make /version return 2");
assert.deepEqual(whole.wants, { code: true, data: false, terraform: false, kubernetes: false, slack: true, run: true });

const cluster = changeGoal("Add a /ready page and deploy it on Kubernetes");
assert.equal(cluster.head, "Add a /ready page");
assert.ok(cluster.wants.run && cluster.wants.kubernetes && !cluster.wants.slack);

assert.equal(changeGoal("Fix the typo and then merge it").wants.run, false);

// Plain code changes, questions and requests about what already runs keep their old handling.
for (const said of [
  "Add a health check",
  "Add a Dockerfile and deploy workflow",
  "Make it live and tell me on Slack if it stops",
  "Deploy it and alert me if it breaks",
  "How do I add a page and deploy it?",
  "Add a page but don't merge and deploy it",
  "Track my data and train, then deploy it",
  "Restart the pods and then tell me",
]) assert.equal(changeGoal(said), null, said);

for (const said of ["List the pages in the README as a table, with what each returns", "Update facts.md with our prices",
  "Please add a section to README.md",
  "When Postgres is stopped, a visitor waits 30 seconds. Make it 5 seconds: add timeout=5 to the ConnectionPool in app.py.",
  "When Postgres is stopped, make app.py wait only 5 seconds", "The title is wrong. Fix it in page.html"]) assert.equal(asksForEdit(said), true, said);
for (const said of ["What is in the README?", "List the files", "Explain app.py", "Explain the README", "Don't change app.py",
  "Add a health check", "When I add a page, where does it go in app.py?", "What does app.py do? Make it short.",
  "When I change app.py, does the app restart?", "When I am in app.py, add what?"]) assert.equal(asksForEdit(said), false, said);

assert.equal(goalOf("Put it on Kubernetes and tell me if it stops").run, true);
assert.equal(goalOf("Scale the deployment on Kubernetes and tell me on Slack").run, false);
const company = chatbotGoal("Deploy a chatbot that answers questions about my company, then tell me on Slack if it stops.");
assert.equal(company.purpose, "Answers questions about my company.");
assert.ok(company.wants.slack && company.wants.chatbot && company.wants.run);
assert.equal(chatbotGoal("Make me a small LangGraph agent for my shop and run it").purpose, "Helps with my shop.");
assert.equal(chatbotGoal("I want a new chatbot").purpose, "");
assert.equal(changeGoal("Create a chatbot for my shop and deploy it"), null);
// The one that is already there is an ordinary app: changing or running it keeps its old handling.
for (const said of ["Deploy my chatbot", "Make the chatbot answer in Urdu and deploy it", "How do I build a chatbot?",
  "Add a page that opens a chatbot", "Fix a bug in the chatbot"]) assert.equal(chatbotGoal(said), null, said);
console.log("goal request: ok");
