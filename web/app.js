const byId = (id) => document.getElementById(id);
const composer = byId("composer");
const input = byId("message");
const notice = byId("notice");
let session;

function node(tag, text, className) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

async function request(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-MercurivOps-Session": session },
    body: JSON.stringify(data),
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function addMessage(role, text) {
  const article = node("article", "", "message");
  article.append(node("strong", role === "user" ? "You" : "MercurivOps"), node("p", text));
  byId("messages").append(article);
}

function showEvidence(evidence) {
  const snapshot = byId("snapshot");
  snapshot.replaceChildren();
  for (const [label, value] of Object.entries(evidence)) {
    const details = document.createElement("details");
    const count = Array.isArray(value) ? ` (${value.length} shown)` : "";
    details.append(node("summary", label + count), node("pre", typeof value === "string" ? value : JSON.stringify(value, null, 2)));
    snapshot.append(details);
  }
}

function showActivity(rows) {
  const activity = byId("activity");
  activity.replaceChildren();
  for (const row of rows) {
    const card = node("article", "", "run");
    card.append(node("strong", row.status), node("p", `${row.repo} · ${row.workflow} @ ${row.ref}`));
    if (row.detail) card.append(node("p", row.detail));
    if (row.status === "pending") {
      const approve = node("button", "Approve and dispatch", "primary");
      approve.type = "button";
      approve.addEventListener("click", () => execute(approve, "/api/approve", { id: row.id }));
      card.append(approve);
    }
    activity.append(card);
  }
}

async function execute(button, path, data) {
  button.disabled = true;
  try {
    showActivity((await request(path, data)).activity);
    notice.textContent = "";
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

for (const button of document.querySelectorAll(".prompts button")) {
  button.addEventListener("click", () => {
    input.value = button.textContent;
    input.focus();
  });
}

composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!session || !input.value.trim()) return;
  const send = composer.querySelector("button");
  if (send.disabled) return;
  send.disabled = true;
  const message = input.value.trim();
  notice.textContent = "Preparing a response…";
  try {
    const result = await request("/api/chat", { message });
    addMessage("user", message);
    addMessage("assistant", result.reply);
    showEvidence(result.evidence);
    if (input.value.trim() === message) input.value = "";
    notice.textContent = "";
    composer.scrollIntoView({ block: "nearest" });
  } catch (error) {
    notice.textContent = error.message;
  } finally {
    send.disabled = false;
  }
});

const stage = byId("stage");
stage.addEventListener("click", () => execute(stage, "/api/stage", {}));
request("/api/state").then((state) => {
  session = state.session;
  byId("mode").textContent = state.mode;
  byId("repository").textContent = state.repo || "Not configured";
  byId("target").textContent = state.canStage
    ? `${state.workflow} @ ${state.ref}`
    : "Configure a GitHub token, repository, workflow and ref to enable dispatch.";
  stage.disabled = !state.canStage;
  state.history.forEach(([role, text]) => addMessage(role, text));
  showActivity(state.activity);
}).catch((error) => { notice.textContent = error.message; });
