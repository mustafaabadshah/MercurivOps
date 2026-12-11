import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { expect, Page, test } from "@playwright/test";

const origin = "http://127.0.0.1:3100";
const api = "http://127.0.0.1:8100/api/v1";
const headers = { Origin: origin };

test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the isolated FastAPI test backend.");

async function capture(page: Page, name: string) {
  if (process.env.MERCURIVOPS_CAPTURE_UI !== "1") return;
  const dir = resolve(process.env.MERCURIVOPS_UI_EVIDENCE || "../../artifacts/m40_3/ui");
  await mkdir(dir, { recursive: true });
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ path: resolve(dir, name + ".png"), animations: "disabled", fullPage: true });
}

async function openAdvancedEngineering(page: Page, projectId: string) {
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  await page.getByLabel("Project for engineering").selectOption(projectId);
}

async function expandDetails(page: Page, summaryText: string) {
  const summary = page.getByText(summaryText, { exact: true });
  const details = summary.locator("xpath=..");
  if (!(await details.evaluate((element) => (element as HTMLDetailsElement).open))) {
    await summary.click();
  }
}

const run = promisify(execFile);

test("provisions reviewed stdio MCP and reopens authorized read evidence", async ({ page }) => {
  test.setTimeout(80_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("reviewed-mcp@example.test");
  await page.getByLabel("Password").fill("disposable-reviewed-mcp-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M41 MCP fixture" } });
  expect(workspace.status()).toBe(201);
  const base = api + "/workspaces/" + (await workspace.json()).id;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByLabel("Connector definition").selectOption("mcp-reviewed-manifest");
  await page.getByLabel("Approved project").selectOption(projectId);
  await page.getByText("Review MCP server and tool schema", { exact: true }).click();
  await expect(page.getByText(/stdio · 2025-11-25/)).toBeVisible();
  await expect(page.getByText(/inspect_project_manifest · Read-only/)).toBeVisible();
  await page.getByRole("button", { name: "Connect project", exact: true }).click();
  await expect(page.getByText("mcp-reviewed-manifest.python.inspect", { exact: true })).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Check health", exact: true }).click();
  await expect(page.getByText(/CONNECTED · checked/)).toBeVisible({ timeout: 20_000 });
  await capture(page, "mcp-connection");
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("project:" + projectId);
  await page.getByRole("textbox", { name: "Message" }).fill("M41 reviewed MCP manifest. What Python runtime does it require?");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("The reviewed manifest declares Python >=3.11.")).toBeVisible({ timeout: 20_000 });
  const evidence = page.getByRole("region", { name: "Connector evidence" });
  await expect(evidence.getByRole("heading", { name: "Verified MCP read" })).toBeVisible();
  const saved = page.url();
  const conversation = new URL(saved).searchParams.get("conversation");
  const evidenceApi = base + "/conversations/" + conversation + "/connector-receipts";
  const receipts = await (await page.request.get(evidenceApi)).json();
  expect(receipts).toHaveLength(1);
  expect(receipts[0].result).toMatchObject({
    requires_python: ">=3.11", server_identity: "mercurivops-reviewed-manifest", protocol_version: "2025-11-25",
  });
  await page.reload();
  await expect(evidence.getByRole("heading", { name: "Verified MCP read" })).toBeVisible();
  await evidence.getByText("View MCP receipt").click();
  await expect(evidence.getByText(receipts[0].operation_id)).toBeVisible();
  await capture(page, "mcp-saved-receipt");
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByRole("button", { name: "Revoke access", exact: true }).click();
  await expect(page.getByRole("region", { name: "Project connectors" }).getByText("Revoked", { exact: true })).toBeVisible();
  const invoke = await page.request.post(base + "/connectors/invoke", { headers, data: {
    connector_id: receipts[0].connector_id, instance_id: receipts[0].instance_id,
    capability_id: receipts[0].capability_id, project_id: projectId, arguments: {},
  } });
  expect(invoke.status()).toBe(404);
  expect(await (await page.request.get(evidenceApi)).json()).toEqual([]);
  await page.goto(saved);
  await expect(page.getByRole("heading", { name: "Chat", exact: true })).toBeVisible();
  await expect(evidence).toHaveCount(0);
  if (process.env.MERCURIVOPS_M41_EVIDENCE) {
    await writeFile(resolve(process.env.MERCURIVOPS_M41_EVIDENCE, "mcp_browser_results.json"), JSON.stringify({
      receipt: receipts[0], saved_conversation: true, real_fastapi_and_stdio: true,
      revoked_invocation_status: invoke.status(), revoked_receipts_withheld: true,
    }, null, 2));
  }
});

test("reviews and approves a project chat patch and reopens verified evidence", async ({ page }, testInfo) => {
  test.setTimeout(65_000);
  const browserErrors: string[] = [];
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("engineering-m407@example.test");
  await page.getByLabel("Password").fill("disposable-engineering-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  page.on("pageerror", error => browserErrors.push(error.message));
  page.on("console", entry => { if (entry.type() === "error") browserErrors.push(entry.text()); });
  const created = await page.request.post(api + "/workspaces", { headers, data: { name: "M40.7 engineering" } });
  const workspace = (await created.json()).id;
  const base = api + "/workspaces/" + workspace;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  const token = await page.request.post(base + "/devices/enroll/start", { headers, data: { device_name: "M40.7 fixture" } });
  const root = testInfo.outputPath("trusted-patch");
  const repo = resolve("../..");
  const python = process.env.MERCURIVOPS_TEST_PYTHON || join(repo, ".venv-agent",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const worker = (action: string, token?: string) => run(python, [
    "tests/browser_patch_worker.py", action, root, "--workspace", workspace,
  ], { cwd: repo, env: { ...process.env, PYTHONPATH: repo, ...(token ? { M407_ENROLLMENT_TOKEN: token } : {}) } });
  const enrolled = JSON.parse((await worker("enroll", (await token.json()).enrollment_token)).stdout);
  const devicePath = base + "/devices/" + enrolled.device_id;
  const grant = await page.request.post(devicePath + "/grants", { headers, data: {
    project_id: projectId, canonical_root: join(root, "source"), capabilities: ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE"],
  } });
  expect(grant.status()).toBe(200);
  const grantId = (await grant.json()).grant_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(workspace);
  await page.getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByRole("combobox", { name: "Project", exact: true }).selectOption(projectId);
  await page.getByLabel("Approved directory").selectOption(grantId);
  await page.getByRole("button", { name: "Prepare disposable copy", exact: true }).click();
  await expect(page.getByText("Preparation queued", { exact: true })).toBeVisible();
  const preparedId = await page.getByText("Preparation ID", { exact: false }).locator("code").innerText();
  await worker("poll");
  await page.getByRole("button", { name: "Refresh preparation", exact: true }).click();
  await expect(page.getByText("Disposable copy ready", { exact: true })).toBeVisible();
  const result = await page.request.get(devicePath + "/operations/" + preparedId);
  const workFile = join((await result.json()).result.result.workspace_root, "pipeline.txt");
  await page.getByRole("button", { name: "Record local snapshot", exact: true }).click();
  await expect(page.getByText("Preparation queued", { exact: true })).toBeVisible();
  await worker("poll");
  await page.getByRole("button", { name: "Refresh preparation", exact: true }).click();
  await expect(page.getByText("Local snapshot recorded", { exact: true })).toBeVisible();
  await page.getByText("Project sources", { exact: true }).click();
  const localSource = page.getByRole("listitem").filter({ hasText: "local:source" });
  await localSource.getByRole("button", { name: "Activate source" }).click();
  await expect(localSource).toContainText("Active");
  const indexedSource = page.getByRole("listitem").filter({ hasText: "fixture/runtime-manifest" });
  await indexedSource.getByRole("button", { name: "Activate source" }).click();
  await expect(indexedSource).toContainText("Active");

  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByLabel("Connector definition").selectOption("project-manifest");
  await page.getByLabel("Approved project").selectOption(projectId);
  await page.getByRole("button", { name: "Connect project", exact: true }).click();
  await expect(page.getByText("project-manifest.python.inspect", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Check health", exact: true }).click();
  await expect(page.getByText(/CONNECTED · checked/)).toBeVisible({ timeout: 20_000 });
  await capture(page, "connections-health");
  const connection = await page.request.get(base + "/connectors/instances/project-manifest/" + projectId);
  const manifestId = (await connection.json()).id;

  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("project:" + projectId);
  await page.getByRole("combobox", { name: "Mode", exact: true }).selectOption("plan");
  await page.getByRole("textbox", { name: "Message" }).fill(
    "Inspect this project and propose a change. M407 fixture " + enrolled.device_id + " " + preparedId + " " + manifestId);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Awaiting exact approval", { exact: true })).toBeVisible({ timeout: 25_000 });
  await expect(page.getByText("Python >=3.11 from the indexed manifest.", { exact: false })).toBeVisible();
  await expect(page.getByText("<b>Fixture markup</b>", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve exact changes" })).toBeVisible();
  await capture(page, "project-approval");
  const conversation = new URL(page.url()).searchParams.get("conversation");
  const operations = base + "/conversations/" + conversation + "/operations";
  const pending = (await (await page.request.get(operations)).json())[0];
  expect(pending.status).toBe("PENDING");
  expect(await readFile(workFile, "utf8")).toBe("before\n");
  expect(JSON.parse((await worker("poll")).stdout).processed).toEqual([]);

  await page.getByRole("button", { name: "Approve exact changes" }).click();
  await expect(page.getByText("Approved and queued", { exact: true })).toBeVisible();
  const applied = JSON.parse((await worker("poll")).stdout);
  expect(applied.processed).toContainEqual({ operation_id: pending.id, status: "SUCCEEDED" });
  expect(applied.worker_pid).not.toBe(enrolled.worker_pid);
  await expect(page.getByText("Verified mutation", { exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Governed operations" }).getByText("+after", { exact: false })).toBeVisible();
  const completed = (await (await page.request.get(operations)).json())[0];
  const resultEvidence = completed.result.result;
  const source = await readFile(join(root, "source", "pipeline.txt"));
  expect(source.toString()).toBe("before\n");
  const changed = await readFile(workFile);
  expect(changed.toString()).toBe("after\n");
  expect(resultEvidence.verification.post_hashes["pipeline.txt"]).toBe(createHash("sha256").update(changed).digest("hex"));
  expect(resultEvidence.verification.source_hashes["pipeline.txt"]).toBe(createHash("sha256").update(source).digest("hex"));
  await capture(page, "verified-patch");
  await page.reload();
  await expect(page.getByText("Verified mutation", { exact: true })).toBeVisible();
  const replay = await page.request.post(base + "/connectors/invoke", { headers, data: {
    connector_id: "local-agent", instance_id: enrolled.device_id, capability_id: "local-agent.workspace.patch",
    project_id: projectId, mode: "plan", arguments: { workspace_operation_id: preparedId, idempotency_key: "m407-browser-patch",
      edits: [{ path: "pipeline.txt", operation: "modify", content: "after\n",
        expected_base_sha256: createHash("sha256").update(source).digest("hex") }] },
  } });
  expect((await replay.json()).operation_id).toBe(pending.id);
  expect(JSON.parse((await worker("poll")).stdout).processed).toEqual([]);
  const foreign = await page.request.post(api + "/workspaces", { headers, data: { name: "Unrelated workspace" } });
  const foreignId = (await foreign.json()).id;
  expect((await page.request.get(operations.replace(workspace, foreignId))).status()).toBe(404);
  expect((await page.request.post(devicePath + "/grants/" + grantId + "/revoke", { headers })).status()).toBe(200);
  expect((await page.request.post(base + "/connectors/invoke", { headers, data: {
    connector_id: "local-agent", instance_id: enrolled.device_id, capability_id: "local-agent.workspace.patch",
    project_id: projectId, mode: "plan", arguments: { workspace_operation_id: preparedId, idempotency_key: "m407-browser-patch",
      edits: [{ path: "pipeline.txt", operation: "modify", content: "after\n",
        expected_base_sha256: createHash("sha256").update(source).digest("hex") }] },
  } })).status()).toBe(403);
  expect((await page.request.post(base + "/connectors/instances/project-manifest/" + projectId + "/revoke",
    { headers })).status()).toBe(200);
  expect((await page.request.post(base + "/connectors/invoke", { headers, data: {
    connector_id: "project-manifest", instance_id: manifestId, capability_id: "project-manifest.python.inspect",
    project_id: projectId, arguments: {},
  } })).status()).toBe(404);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByText("Verified mutation", { exact: true })).toBeVisible();
  expect(await page.locator("body").evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await capture(page, "mobile-verified");
  expect(browserErrors).toEqual([]);
  if (process.env.MERCURIVOPS_M407_EVIDENCE) {
    await writeFile(process.env.MERCURIVOPS_M407_EVIDENCE, JSON.stringify({
      mode: "Actual FastAPI, scripted Deep Agents, separate Local Agent worker processes",
      operation: completed.id, status: completed.status, result: resultEvidence,
      original_source_preserved: true, no_write_before_approval: true, replay: "same operation, no dispatch",
      reopened_conversation: true, cross_workspace_denied: true, revoked_grant_blocked: true,
      revoked_manifest_blocked: true, local_snapshot_and_indexed_source_switch_verified: true,
      worker_processes: { enrollment_pid: enrolled.worker_pid, patch_pid: applied.worker_pid, patch_receipt: applied.processed },
      viewport: [1440, 900, 390, 844], console_error_count: browserErrors.length,
    }, null, 2));
  }
});

test("registers and persists streamed chat against FastAPI", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await capture(page, "login-light");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("backend-browser@example.test");
  await page.getByLabel("Password").fill("fixture-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "Backend integration" } });
  expect(workspace.status()).toBe(201);
  const base = api + "/workspaces/" + (await workspace.json()).id;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://gitlab.com/fixture/project" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await expect(page.getByRole("heading", { name: "What are you working on?" })).toBeVisible();
  await capture(page, "new-chat");
  await page.locator("textarea").fill("Hello from the browser");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Backend-integrated fixture reply.")).toBeVisible();
  await expect(page).toHaveURL(/conversation=/);
  await page.route(base + "/conversations", async route => {
    const response = await route.fetch();
    await route.fulfill({ response, json: [] });
  });
  await page.reload();
  await expect(page.getByText("Backend-integrated fixture reply.")).toBeVisible();
  await page.unroute(base + "/conversations");
  await capture(page, "saved-conversation");
  const generalId = new URL(page.url()).searchParams.get("conversation");
  await page.getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByLabel("Project", { exact: true }).selectOption(projectId);
  await expect(page.getByText("0 indexed files · 0 symbols")).toBeVisible();
  await capture(page, "projects");
  await page.getByRole("button", { name: "Open project chat" }).click();
  await expect(page.getByRole("log").getByText("Hello from the browser", { exact: true })).toHaveCount(0);
  await page.locator("textarea").fill("Review the selected project");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("log").getByText("Review the selected project", { exact: true })).toBeVisible();
  await expect(page).toHaveURL(/conversation=/);
  const projectConversation = new URL(page.url()).searchParams.get("conversation");
  expect(projectConversation).not.toBe(generalId);
  expect((await (await page.request.get(base + "/chat", { params: { conversation_id: generalId! } })).json())[0].content)
    .toBe("Hello from the browser");
  expect((await (await page.request.get(base + "/chat", { params: { conversation_id: projectConversation! } })).json())[0].content)
    .toBe("Review the selected project");
  await page.getByRole("button", { name: "Chat history", exact: true }).click();
  const history = page.getByRole("region", { name: "Saved conversations" });
  await history.getByRole("searchbox", { name: "Search by title" }).fill("Hello from");
  await expect(history.getByRole("button", { name: "Review the selected project", exact: true })).toHaveCount(0);
  await history.getByRole("button", { name: "Hello from the browser", exact: true }).click();
  await expect(page.getByRole("log").getByText("Backend-integrated fixture reply.")).toBeVisible();
  expect(new URL(page.url()).searchParams.get("conversation")).toBe(generalId);
  await page.getByRole("button", { name: "Knowledge", exact: true }).click();
  await page.getByLabel("Search stored technology evidence").fill("Kubernetes");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page.getByText("Fixture evidence for Kubernetes deployments.")).toBeVisible();
  await capture(page, "knowledge");
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByRole("button", { name: "Revoke knowledge search" }).click();
  await expect(page.getByText("Knowledge search access revoked")).toBeVisible();
  expect((await page.request.get(base + "/knowledge/catalogue?q=Kubernetes")).status()).toBe(403);
  const blockedSearch = await page.request.post(base + "/agent/run", {
    headers, data: { question: "List the capabilities and look up Kubernetes evidence" },
  });
  expect(blockedSearch.status()).toBe(200);
  const blockedSearchRun = await blockedSearch.json();
  expect(blockedSearchRun.answer).not.toContain("knowledge.evidence.search");
  expect(blockedSearchRun.tool_calls).toEqual(expect.arrayContaining([
    expect.objectContaining({ tool_name: "knowledge.evidence.search", allowed: false }),
  ]));
  await page.getByRole("button", { name: "Enable knowledge search" }).click();
  await expect(page.getByText("Knowledge search available")).toBeVisible();
  const manifestProject = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(manifestProject.status()).toBe(200);
  const manifestProjectId = (await manifestProject.json()).project_id;
  expect((await page.request.post(base + "/connectors/instances/project-manifest/" + manifestProjectId + "/connect",
    { headers })).status()).toBe(200);
  await page.reload();
  await expandDetails(page, "Advanced settings");
  await expect(page.getByRole("heading", { name: "Project connectors" })).toBeVisible();
  await expect(page.getByText("project-manifest.python.inspect")).toBeVisible();
  await page.getByRole("button", { name: "Check health", exact: true }).click();
  await expect(page.getByText(/CONNECTED · checked/)).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Revoke access", exact: true }).click();
  await expect(page.getByRole("region", { name: "Project connectors" }).getByText("Revoked", { exact: true })).toBeVisible();
  await expect(page.getByText("project-manifest.python.inspect")).toHaveCount(0);
  await page.getByLabel("Connector definition").selectOption("project-proof");
  await page.getByLabel("Approved project").selectOption(manifestProjectId);
  await page.getByLabel("New or replacement credential").fill("synthetic-browser-proof-fixture");
  await page.getByRole("button", { name: "Connect project", exact: true }).click();
  const proof = page.locator(".data-row").filter({ hasText: "Project manifest proof" });
  await expect(proof.getByText("project-proof.manifest.verify", { exact: true })).toBeVisible();
  await expect(page.getByLabel("New or replacement credential")).toHaveValue("");
  await proof.getByRole("button", { name: "Check health" }).click();
  await expect(proof.getByText(/CONNECTED · checked/)).toBeVisible();
  await capture(page, "credential-health");
  await proof.getByRole("button", { name: "Revoke credential" }).click();
  await expect(proof.getByText("Revoked", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByLabel("Appearance").selectOption("dark");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  await capture(page, "settings-dark");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Show navigation" }).click();
  await capture(page, "mobile-navigation");
});

test("uses real connector state and denies inventory after revocation", async ({ page }) => {
  const login = await page.request.get(api + "/auth/github", { maxRedirects: 0 });
  const state = new URL(login.headers().location).searchParams.get("state");
  expect(state).toBeTruthy();
  const callback = await page.request.get(api + "/auth/github/callback", {
    params: { state: state!, code: "fixture" }, maxRedirects: 0,
  });
  expect(callback.status()).toBe(307);
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "GitHub fixture" } });
  expect(workspace.status()).toBe(201);
  const base = api + "/workspaces/" + (await workspace.json()).id;
  const repository = await page.request.post(base + "/repositories", {
    headers, data: { github_id: 401, installation_id: 17 },
  });
  expect(repository.status()).toBe(201);
  const id = (await repository.json()).id;
  expect((await page.request.post(`${base}/repositories/${id}/index`, { headers, data: {} })).status()).toBe(200);

  await page.goto("/");
  await page.getByRole("button", { name: "Executions", exact: true }).click();
  await page.getByLabel("Repository for plans").selectOption(id);
  await page.getByLabel("Objective").fill("Review the indexed CI workflow");
  await page.getByRole("button", { name: "Draft governed plan" }).click();
  await page.getByRole("button", { name: "Approve plan" }).click();
  await page.getByRole("button", { name: "Run step 1" }).click();
  await page.getByRole("button", { name: "Run step 2" }).click();
  await expect(page.getByText("completed", { exact: true }).first()).toBeVisible();
  await capture(page, "execution");
  await expect.poll(async () => {
    const plans = await page.request.get(`${base}/repositories/${id}/plans`);
    return (await plans.json())[0].results.length;
  }).toBe(2);

  const completed = (await (await page.request.get(`${base}/repositories/${id}/plans`)).json())[0];
  expect((await page.request.post(base + "/plans/" + completed.plan_id + "/cancel", { headers, data: {} })).status()).toBe(409);
  await page.getByLabel("Objective").fill("Cancel this draft in the workspace");
  await page.getByRole("button", { name: "Draft governed plan" }).click();
  const draftCard = page.getByRole("article").filter({ hasText: "Cancel this draft in the workspace" });
  await expect(draftCard.getByRole("button", { name: "Cancel local plan" })).toBeVisible();
  const draft = (await (await page.request.get(`${base}/repositories/${id}/plans`)).json())
    .find((plan: { objective: string }) => plan.objective === "Cancel this draft in the workspace");
  await draftCard.getByRole("button", { name: "Cancel local plan" }).click();
  await expect(draftCard.getByText("Local plan cancelled")).toBeVisible();
  const cancellation = await page.request.post(base + "/plans/" + draft.plan_id + "/cancel", { headers, data: {} });
  expect((await cancellation.json()).status).toBe("cancelled");
  expect((await page.request.post(base + "/plans/" + draft.plan_id + "/advance", {
    headers, data: { digest: draft.digest, position: 0 },
  })).status()).toBe(409);
  const otherWorkspace = await page.request.post(api + "/workspaces", { headers, data: { name: "Plan scope fixture" } });
  expect((await page.request.post(api + "/workspaces/" + (await otherWorkspace.json()).id + "/plans/" + draft.plan_id + "/cancel",
    { headers, data: {} })).status()).toBe(404);
  await page.reload();
  await page.getByLabel("Repository for plans").selectOption(id);
  await expect(draftCard.getByText("Local plan cancelled")).toBeVisible();
  await capture(page, "plan-cancellation");
  if (process.env.MERCURIVOPS_M4071_ARTIFACTS) {
    await writeFile(resolve(process.env.MERCURIVOPS_M4071_ARTIFACTS, "plan_cancellation.json"), JSON.stringify({
      plan_id: draft.plan_id, status: "cancelled", repeat: "cancelled", persisted_after_reload: true,
      completed_rejected: true, cross_workspace_denied: true, advance_after_cancellation_denied: true,
    }, null, 2));
  }

  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByLabel("Repository", { exact: true }).selectOption(id);
  await page.getByRole("button", { name: "Enable inventory" }).click();
  await page.getByRole("button", { name: "Snapshot inventory" }).click();
  await expect(page.getByText("README.md", { exact: true })).toBeVisible();
  const connections = await (await page.request.get(base + "/connectors/instances?include_all=true")).json();
  expect(connections).toEqual(expect.arrayContaining([
    expect.objectContaining({ connector_id: "github", target_kind: "repository", target_id: id, status: "active" }),
    expect.objectContaining({ connector_id: "knowledge", target_kind: "workspace", status: "active" }),
  ]));
  await capture(page, "connections");

  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("repo:" + id);
  await page.getByRole("textbox", { name: "Message" }).fill(
    "Analyze this project, inspect its existing CI/CD configuration, research suitable alternatives and tell me which connected capabilities are available.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("log").getByText("Unpriced items")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("github.snapshot.inventory · allowed")).toBeVisible();
  await expect(page.getByText("knowledge.evidence.search · allowed")).toBeVisible();
  await page.getByText(/Repository evidence/).click();
  await expect(page.getByRole("link", { name: ".github/workflows/ci.yml" })).toBeVisible();
  await capture(page, "engineering-scenario");
  const audit = await (await page.request.get(base + "/audit")).json();
  expect(audit.some((event: { action: string }) => event.action === "knowledge.evidence.search")).toBe(true);

  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByLabel("Repository", { exact: true }).selectOption(id);
  await page.getByRole("button", { name: "Revoke inventory access" }).click();
  await expect(page.getByText("Inventory connector revoked")).toBeVisible();
  expect((await page.request.get(`${base}/connectors/github/${id}/inventory`)).status()).toBe(403);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Connections", exact: true })).toBeVisible();
  await expandDetails(page, "Advanced settings");
  await page.getByLabel("Repository", { exact: true }).selectOption(id);
  await expect(page.getByRole("button", { name: "Reconnect inventory" })).toBeVisible();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("repo:" + id);
  await page.getByRole("textbox", { name: "Message" }).fill("Check the inventory access again");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("github.snapshot.inventory · blocked")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText("github.snapshot.inventory · allowed")).toHaveCount(0);
  await expect(page.getByRole("log").getByText(/Available capabilities:/)).not.toContainText("github.snapshot.inventory");
});

test("verifies administrative refresh, rules and workspace settings against FastAPI", async ({ page, browser }) => {
  test.setTimeout(75_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("admin-m4071@example.test");
  await page.getByLabel("Password").fill("disposable-admin-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const created = await page.request.post(api + "/workspaces", { headers, data: { name: "Administration fixture" } });
  expect(created.status()).toBe(201);
  const ws = await created.json();
  const base = api + "/workspaces/" + ws.id;
  await page.reload();
  await page.getByRole("button", { name: "Knowledge", exact: true }).click();
  await page.getByText("Shared ingestion queue").click();
  await expect(page.getByText("kubernetes · unverified · Awaiting first refresh")).toBeVisible();
  const refreshResponse = page.waitForResponse(response => response.url() === base + "/knowledge/refresh");
  await page.getByRole("button", { name: "Refresh stored evidence" }).click();
  const refresh = await (await refreshResponse).json();
  expect(refresh.worker_result).toMatchObject({ status: "SUCCEEDED", outcome: "NEW_REVISION_PERSISTED" });
  await expect(page.getByText(/SUCCEEDED · NEW_REVISION_PERSISTED/)).toBeVisible();
  await expect(page.getByText(/kubernetes · fresh · Last refreshed/)).toBeVisible();
  await capture(page, "knowledge-refresh");
  await page.getByRole("button", { name: "Refresh stored evidence" }).click();
  await expect(page.getByText(/No eligible job claimed/)).toBeVisible();

  await page.getByRole("button", { name: "Automations", exact: true }).click();
  await page.getByLabel("Automation name").fill("Review failed builds");
  await page.getByLabel("Automation trigger").selectOption("workflow_failed");
  await page.getByLabel("Automation action").selectOption("ci_review");
  await page.getByRole("button", { name: "Create automation" }).click();
  await expect(page.getByText("Review failed builds", { exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByText("Review failed builds", { exact: true })).toBeVisible();
  const rules = await (await page.request.get(base + "/automations")).json();
  expect(rules).toEqual([expect.objectContaining({ name: "Review failed builds", trigger_type: "workflow_failed",
    action: "ci_review", enabled: true })]);
  await capture(page, "automations");

  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByLabel("Appearance").selectOption("dark");
  await page.getByRole("button", { name: "Governance and audit" }).click();
  await page.getByRole("button", { name: "Safe Mode (Read-Only)" }).click();
  await expect(page.getByText("safe mode · max L2")).toBeVisible();
  expect((await page.request.post(base + "/automations", { headers, data: {
    name: "Blocked rule", trigger_type: "workflow_failed", action: "ci_review",
  } })).status()).toBe(409);
  await page.getByRole("button", { name: "Emergency Halt", exact: true }).click();
  await expect(page.getByText("emergency halt · max L2")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Appearance")).toHaveValue("dark");
  await page.getByRole("button", { name: "Governance and audit" }).click();
  await expect(page.getByText("emergency halt · max L2")).toBeVisible();
  expect((await (await page.request.get(base + "/control")).json()).kill_switch_state).toBe("emergency_halt");
  await capture(page, "settings-control");
  await page.getByRole("button", { name: "Normal", exact: true }).click();
  await expect(page.getByText("normal · max L2")).toBeVisible();
  await page.getByLabel("Appearance").selectOption("light");
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  await page.getByRole("button", { name: /^Groq\b/ }).click();
  const providerKey = page.locator("#provider-key");
  await providerKey.fill("synthetic-model-key-for-browser");
  await page.getByRole("button", { name: "Activate Groq" }).click();
  await expect.poll(async () => (await (await page.request.get(base + "/model")).json()).provider).toBe("groq");
  await page.reload();
  await expandDetails(page, "Advanced settings");
  await expect(page.getByRole("button", { name: /^Groq.*Workspace BYOK/ })).toBeVisible();
  const providerResponse = await (await page.request.get(base + "/model")).text();
  expect(providerResponse).not.toContain("synthetic-model-key-for-browser");

  const foreign = await browser.newContext();
  try {
    const foreignAccount = await foreign.request.post(api + "/auth/register", {
      headers, data: { email: "foreign-m4071@example.test", password: "disposable-foreign-password" },
    });
    expect(foreignAccount.status()).toBe(201);
    const ruleInput = { name: "Foreign rule", trigger_type: "workflow_failed", action: "ci_review" };
    expect((await foreign.request.post(base + "/knowledge/refresh", { headers, data: {} })).status()).toBe(404);
    expect((await foreign.request.post(base + "/automations", { headers, data: ruleInput })).status()).toBe(404);
    expect((await foreign.request.put(base + "/control", { headers, data: {
      kill_switch_state: "safe_mode", max_autonomy: "L2",
    } })).status()).toBe(404);
    expect((await foreign.request.put(base + "/model", { headers, data: {
      provider: "local", model: "",
    } })).status()).toBe(404);
  } finally {
    await foreign.close();
  }
  const artifactDir = process.env.MERCURIVOPS_M4071_ARTIFACTS;
  if (artifactDir) {
    await writeFile(resolve(artifactDir, "knowledge_refresh.json"), JSON.stringify({
      ...refresh, source_freshness_rendered: true, idle_observed: true, unauthorized_denied: true,
    }, null, 2));
    await writeFile(resolve(artifactDir, "automations_parity.json"), JSON.stringify({
      list_create_status: "FUNCTIONAL_AND_VERIFIED", retained_after_reload: true, unauthorized_denied: true,
      operational_execution: "SIMULATED_OR_INTERNAL", enable_disable_update_history_cancel: "UNSUPPORTED",
    }, null, 2));
    await writeFile(resolve(artifactDir, "settings_parity.json"), JSON.stringify({
      workspace_appearance_control: "PASS", safe_mode_denial_verified: true, halt_persisted: true,
      byok_persisted_and_redacted: true, unauthorized_denied: true, worker_acknowledgement: "NOT APPLICABLE",
    }, null, 2));
  }
});

test("persists real command output in its authorized project conversation", async ({ page }, testInfo) => {
  test.setTimeout(100_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("command-m4071@example.test");
  await page.getByLabel("Password").fill("disposable-command-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const created = await page.request.post(api + "/workspaces", { headers, data: { name: "Command evidence fixture" } });
  expect(created.status()).toBe(201);
  const workspace = (await created.json()).id;
  const workspaceApi = api + "/workspaces/" + workspace;
  const project = await page.request.post(workspaceApi + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  const alternate = await page.request.post(workspaceApi + "/projects/onboard-url", {
    headers, data: { url: "https://gitlab.com/fixture/project" },
  });
  expect(alternate.status()).toBe(200);
  const alternateId = (await alternate.json()).project_id;
  const token = await page.request.post(workspaceApi + "/devices/enroll/start", { headers, data: { device_name: "Command worker" } });
  const root = testInfo.outputPath("trusted-command");
  const repo = resolve("../..");
  const python = process.env.MERCURIVOPS_TEST_PYTHON || join(repo, ".venv-agent",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
  const worker = async (action: string, enrollmentToken?: string) => JSON.parse((await run(python, [
    "tests/browser_patch_worker.py", action, root, "--workspace", workspace, "--command-fixture",
  ], { cwd: repo, env: { ...process.env, PYTHONPATH: repo,
    ...(enrollmentToken ? { M407_ENROLLMENT_TOKEN: enrollmentToken } : {}) } })).stdout);
  const enrolled = await worker("enroll", (await token.json()).enrollment_token);
  const device = workspaceApi + "/devices/" + enrolled.device_id;
  const grant = await page.request.post(device + "/grants", { headers, data: {
    project_id: projectId, canonical_root: join(root, "source"),
    capabilities: ["READ_PROJECT", "WRITE_EXECUTION_WORKSPACE", "EXECUTE_APPROVED_COMMANDS"],
  } });
  expect(grant.status()).toBe(200);
  const grantId = (await grant.json()).grant_id;
  const prepare = await page.request.post(device + "/operations", { headers, data: {
    operation_type: "create_exec_workspace", grant_id: grantId, payload: { prefer_worktree: false },
  } });
  const prepared = (await prepare.json()).operation_id;
  await worker("poll");
  const target = await (await page.request.get(device + "/operations/" + prepared)).json();
  expect(target.status).toBe("SUCCEEDED");

  await page.reload();
  await page.getByLabel("Chat context").selectOption("project:" + projectId);
  await page.getByRole("textbox", { name: "Message" }).fill("Record the trusted verification command result.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page).toHaveURL(/conversation=/);
  const saved = page.url();
  const conversation = new URL(saved).searchParams.get("conversation");
  const evidenceUrl = workspaceApi + "/conversations/" + conversation + "/commands";
  const queue = (mode: string, selectedConversation = conversation) => page.request.post(device + "/operations", {
    headers, data: { operation_type: "run_command", grant_id: grantId, conversation_id: selectedConversation,
      payload: { exec_workspace_id: target.result.result.exec_workspace_id, workspace_operation_id: prepared,
        executable: "python", args: ["verify_fixture.py", mode], max_output_bytes: 512,
        timeout_seconds: mode === "timeout" ? 1 : 10 } },
  });
  expect((await worker("poll")).processed).toEqual([]);
  expect((await queue("success", "missing-conversation")).status()).toBe(404);
  const receipts = [];
  for (const [mode, status, code] of [
    ["success", "SUCCEEDED", 0], ["failure", "FAILED", 7],
    ["large", "SUCCEEDED", 0], ["timeout", "FAILED", -1],
  ] as const) {
    const queued = await queue(mode);
    expect(queued.status()).toBe(200);
    const { operation_id: operation } = await queued.json();
    const polled = await worker("poll");
    expect(polled.processed).toContainEqual({ operation_id: operation, status });
    expect(polled.worker_pid).not.toBe(enrolled.worker_pid);
    const record = (await (await page.request.get(evidenceUrl)).json())
      .find((item: { id: string }) => item.id === operation);
    expect(record.result.result).toMatchObject({
      exit_code: code, truncated: mode === "large", timed_out: mode === "timeout",
    });
    expect(record.result.result.stdout).toContain("<b>trusted fixture output</b>");
    expect(record.result.result.stdout).not.toContain("synthetic-redaction-fixture");
    expect(record.result.result.stdout).not.toContain("synthetic-json-redaction-fixture");
    expect(record.result.result.stderr).toContain("fixture stderr");
    receipts.push({ mode, operation, status, pid: polled.worker_pid, result: record.result.result });
  }
  await page.goto(saved);
  const success = page.getByRole("article").filter({ hasText: "verify_fixture.py success" });
  await success.getByText("python verify_fixture.py success · Exit code 0", { exact: true }).click();
  await expect(success.getByLabel("Standard output")).toContainText("<b>trusted fixture output</b>");
  await expect(success.locator("pre b")).toHaveCount(0);
  await expect(success.getByLabel("Standard error")).toContainText("fixture stderr");
  await capture(page, "persisted-command");
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("project:" + alternateId);
  await expect(page.getByRole("region", { name: "Command evidence" })).toHaveCount(0);
  const recent = workspaceApi + "/conversations";
  await page.route(recent, async route => {
    const response = await route.fetch();
    const rows = await response.json();
    await route.fulfill({ response, json: rows.filter((row: { id: string }) => row.id !== conversation) });
  });
  await page.goto(saved);
  await expect(success).toBeVisible();
  await page.unroute(recent);
  const other = await page.request.post(api + "/workspaces", { headers, data: { name: "Command scope fixture" } });
  expect(other.status()).toBe(201);
  const foreign = (await other.json()).id;
  expect((await page.request.get(evidenceUrl.replace(workspace, foreign))).status()).toBe(404);
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(foreign);
  await expect(page.getByRole("region", { name: "Command evidence" })).toHaveCount(0);
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(workspace);
  await page.goto(saved);
  await expect(success).toBeVisible();
  expect((await page.request.post(device + "/grants/" + grantId + "/revoke", { headers, data: {} })).status()).toBe(200);
  await expect(page.getByRole("region", { name: "Command evidence" })).toHaveCount(0);
  expect(await (await page.request.get(evidenceUrl)).json()).toEqual([]);
  expect((await page.request.get(device + "/operations/" + receipts[0].operation)).status()).toBe(404);
  if (process.env.MERCURIVOPS_M4071_COMMAND) {
    await writeFile(process.env.MERCURIVOPS_M4071_COMMAND, JSON.stringify({
      receipts, separate_worker: true, saved_conversation: true, cross_workspace_denied: true,
      revoked_evidence_denied: true, escaped_markup: true, project_context_isolated: true,
      deep_link_without_recent_entry: true,
    }, null, 2));
  }
});

test("executes governed MCP mutation, persists verified receipt, and enforces revocation", async ({ page }) => {
  test.setTimeout(80_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("mcp-mutate-ui@example.test");
  await page.getByLabel("Password").fill("disposable-mcp-mutate-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M41.1 MCP Mutation UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  const conn = await page.request.post(base + "/connectors/instances/mcp-reviewed-manifest/" + projectId + "/connect", { headers });
  expect(conn.status()).toBe(200);
  const connJson = await conn.json();
  expect(connJson.approval_required_capabilities).toContain("mcp-reviewed-manifest.python.update");

  const dws = await page.request.post(base + "/mcp/disposable-workspace", {
    headers, data: { project_id: projectId },
  });
  expect(dws.status()).toBe(200);
  const dwsJson = await dws.json();

  await page.reload();
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByLabel("Chat context").selectOption("project:" + projectId);
  await page.getByRole("textbox", { name: "Message" }).fill("Track M41.1 governed MCP mutation.");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page).toHaveURL(/conversation=/, { timeout: 10_000 });
  const convId = new URL(page.url()).searchParams.get("conversation");
  expect(convId).toBeTruthy();

  const prop = await page.request.post(base + "/mcp/mutations/propose", {
    headers,
    data: {
      project_id: projectId,
      connector_id: "mcp-reviewed-manifest",
      instance_id: connJson.id,
      exec_workspace_id: dwsJson.exec_workspace_id,
      requires_python: ">=3.12",
      expected_base_sha256: dwsJson.base_sha256,
      idempotency_key: "edge_m41_1_mcp_mut_01",
      conversation_id: convId,
      mode: "execute",
    },
  });
  expect(prop.status()).toBe(200);
  const propJson = await prop.json();
  expect(propJson.status).toBe("PENDING");

  const app = await page.request.post(base + "/mcp/mutations/" + propJson.operation_id + "/approve", {
    headers, data: { operation_digest: propJson.operation_digest },
  });
  expect(app.status()).toBe(200);

  const exec = await page.request.post(base + "/mcp/mutations/" + propJson.operation_id + "/execute", { headers });
  expect(exec.status()).toBe(200);
  expect((await exec.json()).status).toBe("SUCCEEDED");

  await page.reload();
  const evidence = page.getByRole("region", { name: "Connector evidence" });
  await expect(evidence.getByRole("heading", { name: "Verified MCP mutation" })).toBeVisible();
  await evidence.getByText("View MCP mutation receipt").click();
  await expect(evidence.getByText(propJson.operation_id)).toBeVisible();
  await capture(page, "mcp-mutation-saved-receipt");

  const rev = await page.request.post(base + "/connectors/instances/mcp-reviewed-manifest/" + projectId + "/revoke", { headers });
  expect(rev.status()).toBe(200);
  await page.reload();
  await expect(evidence).toHaveCount(0);
});

test("extracts, clarifies, and persists engineering requirements across reload", async ({ page }) => {
  test.setTimeout(80_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m42-reqs-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m42-reqs-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M42 Reqs UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, avoid Kubernetes, keep additional monthly cost zero.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();
  await expect(reqRegion.getByText(/READY_FOR_ARCHITECTURE_GENERATION/)).toBeVisible();
  await capture(page, "m42-requirements-ready");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible({ timeout: 10_000 });
});

test("generates, inspects topology, and invalidates architecture candidates across requirement change", async ({ page }) => {
  test.setTimeout(80_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m43-arch-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m43-arch-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M43 Arch UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, avoid Kubernetes, zero additional monthly cost.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  const archRegion = page.getByRole("region", { name: "Architecture candidates" });
  await expect(archRegion.getByRole("heading", { name: "Architecture candidates" })).toBeVisible({ timeout: 10_000 });
  await archRegion.getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(archRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await expect(archRegion.getByRole("img", { name: /Topology diagram for/ })).toBeVisible();
  await expect(archRegion.getByText(/Rejected architectures/)).toBeVisible();
  await capture(page, "m43-architecture-candidates");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(archRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Also preserve PostgreSQL database.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(archRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("enumerates, inspects DAG, and invalidates pipeline candidates across requirement change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m44-pipe-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m44-pipe-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M44 Pipe UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, avoid Kubernetes, zero additional monthly cost.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  const archRegion = page.getByRole("region", { name: "Architecture candidates" });
  await archRegion.getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(archRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const pipeRegion = page.getByRole("region", { name: "Pipeline candidates" });
  await expect(pipeRegion.getByRole("heading", { name: "Pipeline DAGs" })).toBeVisible({ timeout: 10_000 });
  await pipeRegion.getByRole("button", { name: "Enumerate pipeline DAGs", exact: true }).click();
  await expect(pipeRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await expect(pipeRegion.getByRole("img", { name: /Pipeline DAG for/ })).toBeVisible();
  await expect(pipeRegion.getByText(/states expanded/)).toBeVisible();
  await expect(pipeRegion.getByText(/Stages, artifacts & recovery/)).toBeVisible();
  await capture(page, "m44-pipeline-dags");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(pipeRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Also preserve PostgreSQL database.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(pipeRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("evaluates compatibility, re-ranks with preference profile, and invalidates across requirement change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m45-eval-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m45-eval-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M45 Eval UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, avoid Kubernetes, zero additional monthly cost.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  const archRegion = page.getByRole("region", { name: "Architecture candidates" });
  await archRegion.getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(archRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const pipeRegion = page.getByRole("region", { name: "Pipeline candidates" });
  await pipeRegion.getByRole("button", { name: "Enumerate pipeline DAGs", exact: true }).click();
  await expect(pipeRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const evalRegion = page.getByRole("region", { name: "Compatibility & ranking" });
  await expect(evalRegion.getByRole("heading", { name: "Compatibility & ranking" })).toBeVisible({ timeout: 10_000 });
  await evalRegion.getByRole("button", { name: "Evaluate & rank candidates", exact: true }).click();
  await expect(evalRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await expect(evalRegion.getByText(/Score interval:/).first()).toBeVisible();
  await expect(evalRegion.getByText(/Rejected options/)).toBeVisible();

  await evalRegion.getByLabel("Preference profile").selectOption("minimize_cost");
  await expect(evalRegion.getByText(/Profile: minimize_cost/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m45-compatibility-ranking");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(evalRegion.getByText(/Profile: minimize_cost/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Also preserve PostgreSQL database.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(evalRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("compiles, inspects diff, exports bundle, and invalidates artifacts across requirement change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m46-art-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m46-art-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M46 Art UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, avoid Kubernetes, zero additional monthly cost.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  await page.getByRole("region", { name: "Architecture candidates" }).getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Architecture candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Pipeline candidates" }).getByRole("button", { name: "Enumerate pipeline DAGs", exact: true }).click();
  await expect(page.getByRole("region", { name: "Pipeline candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Compatibility & ranking" }).getByRole("button", { name: "Evaluate & rank candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Compatibility & ranking" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const artRegion = page.getByRole("region", { name: "Compiled artifacts" });
  await expect(artRegion.getByRole("heading", { name: "Compiled artifacts" })).toBeVisible({ timeout: 10_000 });
  await artRegion.getByRole("button", { name: "Compile artifacts", exact: true }).click();
  await expect(artRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await expect(artRegion.getByRole("link", { name: "Export bundle" })).toBeVisible();
  await artRegion.getByRole("button", { name: "View diff", exact: true }).click();
  await expect(artRegion.getByText(/\+\+\+ b\//)).toBeVisible();
  await capture(page, "m46-compiled-artifacts");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(artRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Also preserve PostgreSQL database.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(artRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("estimates cost, updates scenario, persists across reload, and marks stale on budget change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m47-cost-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m47-cost-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M47 Cost UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, preserve PostgreSQL, avoid Kubernetes.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  await page.getByRole("region", { name: "Architecture candidates" }).getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Architecture candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Pipeline candidates" }).getByRole("button", { name: "Enumerate pipeline DAGs", exact: true }).click();
  await expect(page.getByRole("region", { name: "Pipeline candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Compatibility & ranking" }).getByRole("button", { name: "Evaluate & rank candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Compatibility & ranking" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const costRegion = page.getByRole("region", { name: "Pricing and cost intelligence" });
  await costRegion.getByRole("button", { name: "Estimate cost", exact: true }).click();
  await expect(costRegion.getByText(/Known monthly subtotal:/)).toBeVisible({ timeout: 10_000 });
  await costRegion.getByRole("button", { name: "Inspect cost breakdown", exact: true }).click();
  await expect(costRegion.getByText(/Material Unknowns/)).toBeVisible();

  await costRegion.getByLabel("Existing VPS monthly USD").fill("10");
  await costRegion.getByLabel("Monthly builds").fill("500");
  await costRegion.getByRole("button", { name: "Recalculate scenario", exact: true }).click();
  await expect(costRegion.getByText(/Scenario v2/)).toBeVisible({ timeout: 10_000 });
  await expect(costRegion.getByText(/\$10\.00/).first()).toBeVisible();
  await capture(page, "m47-cost-intelligence");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(costRegion.getByText(/Scenario v2/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Keep incremental monthly cost below $5.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(costRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("compares alternatives, updates preference and scenario, selects design, exports package, and invalidates across requirement change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m48-cmp-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m48-cmp-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M48 Compare UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, preserve PostgreSQL, avoid Kubernetes.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  await page.getByRole("region", { name: "Architecture candidates" }).getByRole("button", { name: "Generate architecture candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Architecture candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Pipeline candidates" }).getByRole("button", { name: "Enumerate pipeline DAGs", exact: true }).click();
  await expect(page.getByRole("region", { name: "Pipeline candidates" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await page.getByRole("region", { name: "Compatibility & ranking" }).getByRole("button", { name: "Evaluate & rank candidates", exact: true }).click();
  await expect(page.getByRole("region", { name: "Compatibility & ranking" }).getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });

  const cmpRegion = page.getByRole("region", { name: "Comparative architecture explorer" });
  await cmpRegion.getByRole("button", { name: "Compare alternatives", exact: true }).click();
  await expect(cmpRegion.getByText(/Req rev 2/)).toBeVisible({ timeout: 10_000 });
  await cmpRegion.getByRole("button", { name: "Inspect evidence", exact: true }).first().click();
  await cmpRegion.getByLabel("Comparison preference").selectOption("minimize_cost");
  await cmpRegion.getByRole("button", { name: "Re-rank comparison", exact: true }).click();
  await expect(cmpRegion.getByText(/Pref: minimize_cost/)).toBeVisible({ timeout: 10_000 });

  await cmpRegion.getByLabel("Comparison monthly builds").fill("400");
  await cmpRegion.getByRole("button", { name: "Recalculate comparison", exact: true }).click();
  await cmpRegion.getByRole("button", { name: "Select design", exact: true }).first().click();
  await expect(cmpRegion.getByText(/Selected design:/)).toBeVisible({ timeout: 10_000 });
  await expect(cmpRegion.getByRole("link", { name: "Export package" })).toBeVisible();
  await capture(page, "m48-comparative-explorer");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(cmpRegion.getByText(/Selected design:/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Keep incremental monthly cost below $5.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(cmpRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("runs end-to-end recommendation workflow, selects design, persists across reload, and invalidates on requirement change", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m49-wf-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m49-wf-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M49 Workflow UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const reqRegion = page.getByRole("region", { name: "Project requirements" });
  await expect(reqRegion.getByRole("heading", { name: "Engineering requirements" })).toBeVisible({ timeout: 10_000 });
  await reqRegion.getByLabel("Refine requirement").fill("Deploy to existing VPS, preserve PostgreSQL, avoid Kubernetes.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 2/)).toBeVisible();

  const cmpRegion = page.getByRole("region", { name: "Comparative architecture explorer" });
  await cmpRegion.getByRole("button", { name: "Run recommendation", exact: true }).click();
  await expect(cmpRegion.getByText(/Workflow:/)).toBeVisible({ timeout: 15_000 });
  await cmpRegion.getByRole("button", { name: "Select design", exact: true }).first().click();
  await expect(cmpRegion.getByText(/Selected design:/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m49-recommendation-workflow");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(cmpRegion.getByText(/Workflow:/)).toBeVisible({ timeout: 10_000 });
  await expect(cmpRegion.getByText(/Selected design:/)).toBeVisible({ timeout: 10_000 });

  await reqRegion.getByLabel("Refine requirement").fill("Keep incremental monthly cost below $5.");
  await reqRegion.getByRole("button", { name: "Update requirements", exact: true }).click();
  await expect(reqRegion.getByText(/Revision 3/)).toBeVisible();
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(cmpRegion.getByText(/STALE/).first()).toBeVisible({ timeout: 10_000 });
});

test("executes governed GitHub proposal, approval, PR, and Actions receipt in UI and persists across reload", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m50-gh-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m50-gh-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M50 GitHub UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const ghRegion = page.getByRole("region", { name: "GitHub engineering execution" });
  await expect(ghRegion.getByText(/sandbox\/example-api/)).toBeVisible({ timeout: 10_000 });
  await ghRegion.getByRole("button", { name: "Prepare GitHub PR proposal", exact: true }).click();
  await expect(ghRegion.getByText(/PROPOSED/)).toBeVisible({ timeout: 10_000 });
  await ghRegion.getByRole("button", { name: "Approve exact proposal", exact: true }).click();
  await expect(ghRegion.getByText(/APPROVED/)).toBeVisible({ timeout: 10_000 });
  await ghRegion.getByRole("button", { name: "Execute approved branch, commit & PR", exact: true }).click();
  await expect(ghRegion.getByText(/PR #12/)).toBeVisible({ timeout: 10_000 });
  await expect(ghRegion.getByText(/Actions Run #/)).toBeVisible({ timeout: 10_000 });
  await ghRegion.getByRole("button", { name: "Inspect bounded CI logs", exact: true }).click();
  await expect(ghRegion.getByText(/4 passed in 0\.42s/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m50-github-engineering");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(ghRegion.getByText(/PR #12/)).toBeVisible({ timeout: 10_000 });
});

test("executes governed Jenkins proposal, approval, build, and log/test evidence in UI and persists across reload", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m51-jk-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m51-jk-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M51 Jenkins UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const base = api + "/workspaces/" + wsId;
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const jkRegion = page.getByRole("region", { name: "Jenkins engineering execution" });
  await expect(jkRegion.getByText(/controlled_harness/)).toBeVisible({ timeout: 10_000 });
  await jkRegion.getByRole("button", { name: "Prepare Jenkins build proposal", exact: true }).click();
  await expect(jkRegion.getByText(/PROPOSED/)).toBeVisible({ timeout: 10_000 });
  await jkRegion.getByRole("button", { name: "Approve exact build", exact: true }).click();
  await expect(jkRegion.getByText(/APPROVED/)).toBeVisible({ timeout: 10_000 });
  await jkRegion.getByRole("button", { name: "Dispatch approved Jenkins build", exact: true }).click();
  await expect(jkRegion.getByText(/Jenkins Build #/)).toBeVisible({ timeout: 10_000 });
  await jkRegion.getByRole("button", { name: "Inspect bounded Jenkins logs & tests", exact: true }).click();
  await expect(jkRegion.getByText(/passed/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m51-jenkins-engineering");

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  await expect(jkRegion.getByText(/Jenkins Build #/)).toBeVisible({ timeout: 10_000 });
});

test("provisions self-service connection and quarantined custom MCP in Connections UI and enforces revocation", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m51-1-conn-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m51-1-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M51.1 Connections UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");

  const ssRegion = page.getByRole("region", { name: "Self-service provider connections" });
  await expect(ssRegion.getByRole("heading", { name: "Self-service connections (v3.1)" })).toBeVisible({ timeout: 10_000 });
  await ssRegion.getByLabel("Connection label").fill("My GitHub Personal");
  await ssRegion.getByLabel("Resource").fill("user-a/my-repo");
  await ssRegion.getByLabel("Scoped token").fill("ghp_synthetic_ui_token");
  await ssRegion.getByRole("button", { name: "Connect account", exact: true }).click();
  await expect(ssRegion.getByText(/My GitHub Personal/)).toBeVisible({ timeout: 10_000 });

  await ssRegion.getByLabel("MCP server name").fill("custom-docs-mcp");
  await ssRegion.getByLabel("Endpoint").fill("https://mcp.example.internal");
  await ssRegion.getByRole("button", { name: "Register custom MCP", exact: true }).click();
  await expect(ssRegion.getByText(/custom-docs-mcp/)).toBeVisible({ timeout: 10_000 });
  await expect(ssRegion.getByText(/REVIEW_REQUIRED/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m51_1-self-service-connections");

  await ssRegion.getByRole("button", { name: "Revoke connection", exact: true }).click();
  await expect(ssRegion.getByText(/REVOKED/)).toBeVisible({ timeout: 10_000 });
});

test("M52 GitLab CI/CD and Azure Pipelines self-service connections and governed CI execution", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m52-ci-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m52-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M52 4-Provider CI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const projectRes = await page.request.post(`${api}/workspaces/${wsId}/projects/onboard-url`, {
    headers,
    data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(projectRes.status()).toBe(200);
  const projectId = (await projectRes.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");

  const ssRegion = page.getByRole("region", { name: "Self-service provider connections" });
  await expect(ssRegion.getByRole("heading", { name: "Self-service connections (v3.1)" })).toBeVisible({ timeout: 10_000 });
  await ssRegion.getByLabel("Provider").selectOption("gitlab");
  await ssRegion.getByLabel("Connection label").fill("My GitLab CI");
  await ssRegion.getByLabel("Resource").fill("acme/platform-api");
  await ssRegion.getByLabel("Scoped token").fill("glpat-test-token-123");
  await ssRegion.getByRole("button", { name: "Connect account", exact: true }).click();
  await expect(ssRegion.getByText(/My GitLab CI/)).toBeVisible({ timeout: 10_000 });

  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  const ciRegion = page.getByRole("region", { name: "GitLab and Azure Pipelines CI execution" });
  await expect(ciRegion.getByText(/GitLab & Azure Pipelines CI \(M52\)/)).toBeVisible({ timeout: 10_000 });
  await ciRegion.getByRole("button", { name: "Run approved GitLab pipeline", exact: true }).click();
  await expect(ciRegion.getByText(/GitLab pipeline #401: SUCCEEDED/)).toBeVisible({ timeout: 10_000 });
  await ciRegion.getByRole("button", { name: "Run approved Azure pipeline", exact: true }).click();
  await expect(ciRegion.getByText(/Azure build #801: SUCCEEDED/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m52-gitlab-azure-ci");
});

test("M53 Docker and Podman container build, digest verification and registry connection", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m53-cnt-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m53-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M53 Containers UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const projectRes = await page.request.post(`${api}/workspaces/${wsId}/projects/onboard-url`, {
    headers,
    data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(projectRes.status()).toBe(200);
  const projectId = (await projectRes.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced settings");
  const ssRegion = page.getByRole("region", { name: "Self-service provider connections" });
  await ssRegion.getByLabel("Provider").selectOption("container_registry");
  await ssRegion.getByLabel("Connection label").fill("My GHCR Registry");
  await ssRegion.getByLabel("Resource").fill("ghcr.io/acme/api");
  await ssRegion.getByLabel("Scoped token").fill("ghcr_synthetic_m53_token");
  await ssRegion.getByRole("button", { name: "Connect account", exact: true }).click();
  await expect(ssRegion.getByText(/My GHCR Registry/)).toBeVisible({ timeout: 10_000 });

  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);
  const cntRegion = page.getByRole("region", { name: "Containers Docker Podman execution" });
  await expect(cntRegion.getByText(/Containers \(docker/)).toBeVisible({ timeout: 10_000 });
  await cntRegion.getByRole("button", { name: "Build & verify container image", exact: true }).click();
  await expect(cntRegion.getByText(/Built mercurivops\/api:m53 \(sha256:/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m53-container-engineering");
});

test("M54 tool readiness, enrolled Local Agent device, and governed tool installation", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m54-tools-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m54-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M54 Tools UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const projectRes = await page.request.post(`${api}/workspaces/${wsId}/projects/onboard-url`, {
    headers,
    data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(projectRes.status()).toBe(200);
  const projectId = (await projectRes.json()).project_id;

  // Enroll an active Local Agent device in this workspace
  const tokRes = await page.request.post(`${api}/workspaces/${wsId}/devices/enroll/start`, {
    headers,
    data: { device_name: "m54-win-dev" },
  });
  expect(tokRes.status()).toBe(200);
  const tok = (await tokRes.json()).enrollment_token;
  const enrRes = await page.request.post(`${api}/workspaces/${wsId}/devices/enroll/complete`, {
    headers,
    data: {
      enrollment_token: tok,
      display_name: "m54-win-dev",
      os_family: "windows",
      arch: "AMD64",
      agent_version: "0.35.0",
      capabilities: ["env_inventory", "tool_install"],
    },
  });
  expect(enrRes.status()).toBe(200);

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const tlRegion = page.getByRole("region", { name: "Tool readiness and governed installation" });
  await expect(tlRegion.getByText(/Environment Tools \(M54\)/)).toBeVisible({ timeout: 10_000 });
  await tlRegion.getByRole("button", { name: "Install approved OpenTofu CLI", exact: true }).click();
  await expect(tlRegion.getByText(/Installed opentofu \(opentofu v1\.8\.8\): SUCCEEDED/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m54-tool-management");
});

test("M55 governed SSH connection, pinned host key, and remote engineering operation", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m55-ssh-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m55-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M55 SSH UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const projectRes = await page.request.post(`${api}/workspaces/${wsId}/projects/onboard-url`, {
    headers,
    data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(projectRes.status()).toBe(200);
  const projectId = (await projectRes.json()).project_id;

  const sshConn = await page.request.post(`${api}/workspaces/${wsId}/ssh/connections`, {
    headers,
    data: {
      host: "10.24.0.15",
      port: 22,
      username: "deploy",
      auth_method: "private_key_brokered",
      route: "DIRECT_BACKEND",
      authorized_root: "/srv/app",
      algorithm: "ssh-ed25519",
      fingerprint_sha256: "SHA256:m55ControlledHostKeyEd25519Fingerprint",
      private_key_or_secret: "-----BEGIN OPENSSH PRIVATE KEY-----\nTEST\n-----END OPENSSH PRIVATE KEY-----",
    },
  });
  expect(sshConn.status()).toBe(200);

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const sshRegion = page.getByRole("region", { name: "SSH remote engineering" });
  await expect(sshRegion.getByText(/SSH Remote \(deploy@10\.24\.0\.15\)/)).toBeVisible({ timeout: 10_000 });
  await expect(sshRegion.getByText(/SHA256:m55ControlledHostKeyEd25519Fingerprint/)).toBeVisible();
  await sshRegion.getByRole("button", { name: "Run approved remote SSH update", exact: true }).click();
  await expect(sshRegion.getByText(/SSH ssh\.file\.write .*: SUCCEEDED/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m55-ssh-remote-engineering");
});

test("M56 governed OpenTofu plan, approval, apply, and verified state serial", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m56-iac-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m56-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M56 IaC UI" } });
  expect(workspace.status()).toBe(201);
  const wsId = (await workspace.json()).id;
  const projectRes = await page.request.post(`${api}/workspaces/${wsId}/projects/onboard-url`, {
    headers,
    data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(projectRes.status()).toBe(200);
  const projectId = (await projectRes.json()).project_id;

  await page.reload();
  await page.getByRole("combobox", { name: "Workspace" }).selectOption(wsId);
  await page.getByRole("button", { name: "Chat", exact: true }).click();
  await openAdvancedEngineering(page, projectId);

  const iacRegion = page.getByRole("region", { name: "IaC and configuration management" });
  await expect(iacRegion.getByText(/IaC \(opentofu/)).toBeVisible({ timeout: 10_000 });
  await iacRegion.getByRole("button", { name: "Plan, approve & apply OpenTofu", exact: true }).click();
  await expect(iacRegion.getByText(/Applied .* -> serial 2: SUCCEEDED/)).toBeVisible({ timeout: 10_000 });
  await capture(page, "m56-iac-engineering");
});

test("M57 verifies AWS scope and approves a graceful stop from chat", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m57-aws-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m57-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M57 AWS UI" } });
  expect(workspace.status()).toBe(201);
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByLabel("Chat context").selectOption("project:" + (await project.json()).project_id);
  await expect(page.getByRole("heading", { name: "What are you working on?" })).toBeVisible();
  await expect(page.getByLabel("Message")).toBeInViewport();
  await expect(page.getByText("AWS role and resource inspection", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Comparative architecture explorer" })).toHaveCount(0);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await page.getByText("AWS role and resource inspection", { exact: true }).click();
  await page.getByLabel("Connection name", { exact: true }).fill("Fixture AWS role");
  await page.getByLabel("AWS account ID").fill("123456789012");
  await page.getByLabel("IAM role ARN").fill("arn:aws:iam::123456789012:role/ReadOnly");
  await page.getByLabel("AWS region").fill("us-east-1");
  await page.getByRole("button", { name: "Save AWS role" }).click();
  await expect(page.getByText(/verification pending · us-east-1/)).toBeVisible();
  await page.getByRole("button", { name: "Verify AWS role" }).click();
  await expect(page.getByText(/connected · us-east-1/)).toBeVisible();
  await page.getByLabel("VPC ID").fill("vpc-0123456789abcdef0");
  await page.getByRole("button", { name: "Grant VPC read" }).click();
  await expect(page.getByText("VPC read granted.")).toBeVisible();
  await page.getByRole("button", { name: "Inspect VPC" }).click();
  await expect(page.getByText("10.32.0.0/16", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Revoke VPC grant" }).click();
  await expect(page.getByText("VPC read grant revoked.")).toBeVisible();
  await page.getByRole("button", { name: "Inspect VPC" }).click();
  await expect(page.getByText("An active resource grant is required for this VPC.")).toBeVisible();
  await page.getByLabel("Resource type").selectOption("subnet");
  await page.getByLabel("subnet ID").fill("subnet-0123456789abcdef0");
  await page.getByRole("button", { name: "Grant subnet read" }).click();
  await expect(page.getByText("Subnet read granted.")).toBeVisible();
  await page.getByRole("button", { name: "Inspect subnet" }).click();
  await expect(page.getByText("10.32.1.0/24", { exact: true })).toBeVisible();
  await page.getByLabel("Resource type").selectOption("instance");
  await page.getByLabel("EC2 instance ID").fill("i-0123456789abcdef0");
  await page.getByRole("button", { name: "Grant EC2 instance read" }).click();
  await expect(page.getByText("EC2 instance read granted.")).toBeVisible();
  await page.getByRole("button", { name: "Inspect EC2 instance" }).click();
  await expect(page.getByText("t3.micro", { exact: true })).toBeVisible();
  await capture(page, "m57-aws-ec2-instance");
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  const chatAws = page.getByLabel("AWS connection");
  await chatAws.selectOption({ label: "Fixture AWS role · 123456789012 · us-east-1" });
  await page.getByLabel("Message").fill("Inspect my fixture EC2 instance");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Instance type t3.micro · stopped.", { exact: true })).toBeVisible();
  await expect(page.getByText("aws.ec2.instance.inspect · allowed", { exact: true })).toBeVisible();
  await capture(page, "m57-chat-first-desktop");
  await page.reload();
  await expect(chatAws).not.toHaveValue("");
  await expect(page.getByText("Instance type t3.micro · stopped.", { exact: true })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 780 });
  await expect(page.getByLabel("Message")).toBeInViewport();
  await capture(page, "m57-chat-first-mobile");
  await page.setViewportSize({ width: 1280, height: 900 });
  const connectionId = await chatAws.inputValue();
  const fixture = "http://127.0.0.1:8100/__browser_fixture/cloud-stop/";
  const provisioned = await page.request.post(fixture + connectionId + "/grant", { headers });
  expect(provisioned.status()).toBe(200);
  expect((await provisioned.json()).writes).toBe(0);
  await page.getByLabel("Mode").selectOption("execute");
  await page.getByLabel("Message").fill("Prepare a graceful stop of my fixture EC2 instance");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const cloud = page.getByRole("region", { name: "EC2 operations" });
  await expect(cloud.getByText("Awaiting approval")).toBeVisible();
  const conversationId = new URL(page.url()).searchParams.get("conversation");
  const operations = await page.request.get(api + "/workspaces/" + id + "/conversations/" + conversationId + "/cloud-stops");
  const [operation] = await operations.json();
  const tick = fixture + operation.operation_id + "/tick";
  expect(await (await page.request.post(tick, { headers })).json()).toEqual({ writes: 0, status: "PENDING" });
  await cloud.getByRole("button", { name: "Approve graceful stop" }).click();
  await expect(cloud.getByText("Approved and queued")).toBeVisible();
  expect(await (await page.request.post(tick, { headers })).json()).toEqual({ writes: 1, status: "VERIFIED" });
  await expect(cloud.getByText("Stopped state observed")).toBeVisible();
  await expect(cloud.getByText("Which action caused this state remains uncertain.")).toBeVisible();
  await page.reload();
  await expect(cloud.getByText("Stopped state observed")).toBeVisible();
  await capture(page, "m57-graceful-stop");
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await page.getByText("AWS role and resource inspection", { exact: true }).click();
  await page.getByRole("combobox", { name: "AWS connection", exact: true }).selectOption({ label: "Fixture AWS role" });
  await page.getByLabel("Resource type").selectOption("instance");
  await page.getByLabel("EC2 instance ID").fill("i-0123456789abcdef0");
  await page.getByRole("button", { name: "Revoke EC2 instance grant" }).click();
  await expect(page.getByText("EC2 instance read grant revoked.")).toBeVisible();
  await page.getByRole("button", { name: "Inspect EC2 instance" }).click();
  await expect(page.getByText("An active resource grant is required for this instance.")).toBeVisible();
  await page.getByRole("button", { name: "Revoke AWS connection" }).click();
  await expect(page.getByText(/revoked · us-east-1/)).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await expect(cloud).toHaveCount(0);
});

test("M58 verifies exact Azure read grants and governs VM deallocation from chat", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m58-azure-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m58-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M58 Azure UI" } });
  expect(workspace.status()).toBe(201);
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  const azure = page.getByRole("region", { name: "Azure Cloud", exact: true });
  await azure.getByRole("combobox", { name: "Project for Azure connections", exact: true }).selectOption(projectId);
  await azure.getByText("Azure Cloud connections", { exact: true }).click();
  await azure.getByLabel("Azure connection name").fill("Fixture Entra workload");
  await azure.getByLabel("Entra tenant ID").fill("11111111-1111-1111-1111-111111111111");
  await azure.getByLabel("Application client ID").fill("22222222-2222-2222-2222-222222222222");
  const subscription = "33333333-3333-3333-3333-333333333333";
  await azure.getByLabel("Azure subscription ID").fill(subscription);
  await azure.getByRole("button", { name: "Save Azure connection" }).click();
  await expect(azure.getByText("verification pending", { exact: true })).toBeVisible();
  await azure.getByRole("button", { name: "Verify Azure subscription" }).click();
  await expect(azure.getByText("connected", { exact: true })).toBeVisible();
  await azure.getByLabel("ARM resource ID").fill("/subscriptions/" + subscription +
    "/resourceGroups/lab/providers/Microsoft.Compute/virtualMachines/sample");
  await azure.getByRole("button", { name: "Grant Azure read", exact: true }).click();
  await expect(azure.getByText("Azure read granted.", { exact: true })).toBeVisible();
  await azure.getByRole("button", { name: "Inspect Azure resource" }).click();
  await expect(azure.getByText("Standard_B1s", { exact: true })).toBeVisible();
  await azure.getByRole("button", { name: "Revoke Azure read grant" }).click();
  await expect(azure.getByText("Azure read grant revoked.", { exact: true })).toBeVisible();
  await azure.getByRole("button", { name: "Inspect Azure resource" }).click();
  await expect(azure.getByRole("alert")).toContainText("An active exact Azure read grant is required.");
  const connection = await azure.getByRole("combobox", { name: "Azure Cloud connection", exact: true }).inputValue();
  const fixture = "http://127.0.0.1:8100/__browser_fixture/azure-deallocate/";
  const provisioned = await page.request.post(fixture + connection + "/grant", { headers });
  expect(provisioned.status()).toBe(200);
  expect((await provisioned.json()).effects).toBe(0);
  await expandDetails(page, "Advanced provider setup");
  await azure.getByText("Azure Cloud connections", { exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await azure.getByText("Azure Cloud connections", { exact: true }).click();
  await azure.getByRole("button", { name: "Register reviewed VM" }).click();
  await expect(azure.getByText("Reviewed Azure VM registered for management.")).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByRole("combobox", { name: "Chat context" }).selectOption("project:" + projectId);
  await page.getByRole("combobox", { name: "Azure connection", exact: true }).selectOption(connection);
  await page.getByLabel("Mode").selectOption("execute");
  await page.getByLabel("Message").fill("Prepare deallocation of my fixture Azure VM");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const card = page.getByRole("region", { name: "Azure VM operations" });
  await expect(card.getByText("Awaiting approval")).toBeVisible();
  const conversationId = new URL(page.url()).searchParams.get("conversation");
  const operations = await page.request.get(api + "/workspaces/" + id + "/conversations/" + conversationId + "/azure-deallocations");
  const [operation] = await operations.json();
  const tick = fixture + operation.operation_id + "/tick";
  expect(await (await page.request.post(tick, { headers })).json()).toEqual({ effects: 0, status: "PENDING" });
  await card.getByRole("button", { name: "Approve deallocation" }).click();
  await expect(card.getByText("Approved and queued")).toBeVisible();
  await expect.poll(async () => (await page.request.post(tick, { headers })).json())
    .toEqual({ effects: 1, status: "VERIFIED" });
  await expect(card.getByText("Deallocated state observed")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Azure connection", exact: true })).toHaveValue(connection);
  await expect(card.getByText("Deallocated state observed")).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await azure.getByText("Azure Cloud connections", { exact: true }).click();
  await azure.getByRole("combobox", { name: "Azure Cloud connection", exact: true }).selectOption(connection);
  await azure.getByRole("button", { name: "Revoke Azure connection", exact: true }).click();
  await expect(azure.getByText("revoked", { exact: true })).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await expect(card).toHaveCount(0);
});

test("M59 verifies exact GCP reads and governs instance stop from chat", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m59-gcp-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m59-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M59 GCP UI" } });
  expect(workspace.status()).toBe(201);
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  const gcp = page.getByRole("region", { name: "Google Cloud", exact: true });
  await gcp.getByRole("combobox", { name: "Project for GCP connections", exact: true }).selectOption(projectId);
  await gcp.getByText("Google Cloud connections", { exact: true }).click();
  await gcp.getByLabel("GCP connection name").fill("Fixture GCP workload");
  await gcp.getByLabel("Project ID").fill("mercurivops-lab");
  await gcp.getByLabel("Service account").fill("worker@mercurivops-lab.iam.gserviceaccount.com");
  await gcp.getByLabel("Federation audience").fill(
    "//iam.googleapis.com/projects/mercurivops-lab/locations/global/workloadIdentityPools/mvo-pool/providers/mvo-provider");
  await gcp.getByRole("button", { name: "Save GCP connection" }).click();
  await expect(gcp.getByText("verification pending", { exact: true })).toBeVisible();
  await gcp.getByRole("button", { name: "Verify GCP project" }).click();
  await expect(gcp.getByText("connected", { exact: true })).toBeVisible();
  const instancePath = "projects/mercurivops-lab/zones/us-central1-a/instances/web-instance-1";
  await gcp.getByLabel("GCP resource path").fill(instancePath);
  await gcp.getByRole("button", { name: "Grant GCP read", exact: true }).click();
  await expect(gcp.getByText("GCP read granted.", { exact: true })).toBeVisible();
  await gcp.getByRole("button", { name: "Inspect GCP resource" }).click();
  await expect(gcp.getByText("e2-medium", { exact: true })).toBeVisible();
  await gcp.getByRole("button", { name: "Revoke GCP read grant" }).click();
  await expect(gcp.getByText("GCP read grant revoked.", { exact: true })).toBeVisible();
  await gcp.getByRole("button", { name: "Inspect GCP resource" }).click();
  await expect(gcp.getByRole("alert")).toContainText("An active exact GCP read grant is required.");
  const connection = await gcp.getByRole("combobox", { name: "Google Cloud connection", exact: true }).inputValue();
  const fixture = "http://127.0.0.1:8100/__browser_fixture/gcp-stop/";
  const provisioned = await page.request.post(fixture + connection + "/grant", { headers });
  expect(provisioned.status()).toBe(200);
  await expandDetails(page, "Advanced provider setup");
  await gcp.getByText("Google Cloud connections", { exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await gcp.getByText("Google Cloud connections", { exact: true }).click();
  await gcp.getByRole("button", { name: "Register reviewed instance" }).click();
  await expect(gcp.getByText("Reviewed GCP instance registered for management.")).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByRole("combobox", { name: "Chat context" }).selectOption("project:" + projectId);
  await page.getByRole("combobox", { name: "GCP connection", exact: true }).selectOption(connection);
  await page.getByLabel("Mode").selectOption("execute");
  await page.getByLabel("Message").fill("Prepare a graceful stop of my fixture GCP instance");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const card = page.getByRole("region", { name: "GCP instance operations" });
  await expect(card.getByText("Awaiting approval")).toBeVisible();
  const conversationId = new URL(page.url()).searchParams.get("conversation");
  const operations = await page.request.get(api + "/workspaces/" + id + "/conversations/" + conversationId + "/gcp-stops");
  const [operation] = await operations.json();
  const tick = fixture + operation.operation_id + "/tick";
  expect(await (await page.request.post(tick, { headers })).json()).toEqual({ status: "PENDING" });
  await card.getByRole("button", { name: "Approve graceful stop" }).click();
  await expect(card.getByText("Approved and queued")).toBeVisible();
  await expect.poll(async () => (await page.request.post(tick, { headers })).json())
    .toEqual({ status: "VERIFIED" });
  await expect(card.getByText("Stopped state observed")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("combobox", { name: "GCP connection", exact: true })).toHaveValue(connection);
  await expect(card.getByText("Stopped state observed")).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  await gcp.getByText("Google Cloud connections", { exact: true }).click();
  await gcp.getByRole("combobox", { name: "Google Cloud connection", exact: true }).selectOption(connection);
  await gcp.getByRole("button", { name: "Revoke GCP connection", exact: true }).click();
  await expect(gcp.getByText("revoked", { exact: true })).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await expect(card).toHaveCount(0);
});

test("M60 governs a Kubernetes Deployment rolling restart from chat", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m60-kube-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m60-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M60 Kube UI" } });
  expect(workspace.status()).toBe(201);
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Connections", exact: true }).click();
  await expandDetails(page, "Advanced provider setup");
  const kube = page.getByRole("region", { name: "Kubernetes", exact: true });
  await kube.getByRole("combobox", { name: "Project for Kubernetes connections", exact: true }).selectOption(projectId);
  await kube.getByText("Kubernetes connections", { exact: true }).click();
  await kube.getByLabel("Kubernetes connection name").fill("Fixture cluster");
  await kube.getByLabel("Cluster ID").fill("reviewed-cluster");
  await kube.getByLabel("API server").fill("https://cluster.example.test");
  await kube.getByLabel("Namespace").fill("staging");
  await kube.getByLabel("Credential reference").fill("kube-token-ref");
  await kube.getByRole("button", { name: "Save Kubernetes connection" }).click();
  await expect(kube.getByText("verification pending", { exact: true })).toBeVisible();
  await kube.getByRole("button", { name: "Verify Kubernetes namespace" }).click();
  await expect(kube.getByText("connected", { exact: true })).toBeVisible();
  const connection = await kube.getByRole("combobox", { name: "Kubernetes connection", exact: true }).inputValue();
  const fixture = "http://127.0.0.1:8100/__browser_fixture/kube-restart/";
  const provisioned = await page.request.post(fixture + connection + "/grant", { headers });
  expect(provisioned.status()).toBe(200);
  await kube.getByText("Kubernetes connections", { exact: true }).click();
  await kube.getByText("Kubernetes connections", { exact: true }).click();
  const instancePath = "namespaces/staging/deployments/web";
  await kube.getByLabel("Resource path").fill(instancePath);
  await kube.getByRole("button", { name: "Grant Kubernetes read", exact: true }).click();
  await expect(kube.getByText("Kubernetes read granted.", { exact: true })).toBeVisible();
  await kube.getByRole("button", { name: "Register reviewed Deployment" }).click();
  await expect(kube.getByText("Reviewed Kubernetes Deployment registered for management.")).toBeVisible();
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Chat", exact: true }).click();
  await page.getByRole("combobox", { name: "Chat context" }).selectOption("project:" + projectId);
  await page.getByRole("combobox", { name: "Kubernetes connection", exact: true }).selectOption(connection);
  await page.getByLabel("Mode").selectOption("execute");
  await page.getByLabel("Message").fill("Prepare a rolling restart of my fixture Kubernetes Deployment");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const card = page.getByRole("region", { name: "Kubernetes restart operations" });
  await expect(card.getByText("Awaiting approval")).toBeVisible();
  const conversationId = new URL(page.url()).searchParams.get("conversation");
  const operations = await page.request.get(api + "/workspaces/" + id + "/conversations/" + conversationId + "/kube-restarts");
  const [operation] = await operations.json();
  const tick = fixture + operation.operation_id + "/tick";
  expect(await (await page.request.post(tick, { headers })).json()).toEqual({ status: "PENDING" });
  await card.getByRole("button", { name: "Approve rolling restart" }).click();
  await expect(card.getByText("Approved and queued")).toBeVisible();
  await expect.poll(async () => (await page.request.post(tick, { headers })).json())
    .toEqual({ status: "VERIFIED" });
  await expect(card.getByText("Rollout observed")).toBeVisible();
  await page.reload();
  await expect(page.getByRole("combobox", { name: "Kubernetes connection", exact: true })).toHaveValue(connection);
  await expect(card.getByText("Rollout observed")).toBeVisible();
});

test("M60 Helm chart generation and release plan render accurately", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m60-helm-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m60-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M60 Helm UI" } });
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  await page.getByRole("combobox", { name: "Project for engineering" }).selectOption(projectId);
  await page.getByText("Helm engineering", { exact: true }).click();
  await page.getByLabel("Chart name").fill("web");
  await page.getByRole("button", { name: "Generate chart" }).click();
  await expect(page.getByText("web · 0.1.0", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Prepare release plan" }).click();
  await expect(page.getByText("static validation", { exact: true })).toBeVisible();
  await expect(page.getByText("helm_install, helm_upgrade, helm_rollback, helm_uninstall", { exact: true })).toBeVisible();
});

test("M60 GitOps drift comparison classifies material drift", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m60-gitops-ui@example.test");
  await page.getByLabel("Password").fill("disposable-m60-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M60 GitOps UI" } });
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  await page.getByRole("combobox", { name: "Project for engineering" }).selectOption(projectId);
  await page.getByText("GitOps drift intelligence", { exact: true }).click();
  const desired = JSON.stringify({ kind: "Deployment", metadata: { name: "web" }, spec: { replicas: 3 } });
  const live = JSON.stringify({ kind: "Deployment", metadata: { name: "web", uid: "x", resourceVersion: "1" },
    spec: { replicas: 2 }, status: { readyReplicas: 2 } });
  const desiredDigest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(desired));
  const desiredHex = Array.from(new Uint8Array(desiredDigest)).map(b => b.toString(16).padStart(2, "0")).join("");
  await page.getByRole("textbox", { name: "Repository", exact: true }).fill("fixture/manifests");
  await page.getByLabel("Base commit").fill("a".repeat(40));
  await page.getByLabel("Manifest path").fill("apps/web/deployment.yaml");
  await page.getByLabel("Cluster").fill("reviewed-cluster");
  await page.getByLabel("Namespace").fill("staging");
  await page.getByLabel("Resource").fill("web");
  await page.getByLabel("Desired SHA-256").fill(desiredHex);
  await page.getByLabel("Desired manifest JSON").fill(desired);
  await page.getByLabel("Live manifest JSON").fill(live);
  await page.getByRole("button", { name: "Compare desired vs live" }).click();
  await expect(page.getByText("material drift", { exact: true })).toBeVisible();
});

test("M61 repository-to-deployment workflow verifies real application health and cleanup", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("m61-browser@example.test");
  await page.getByLabel("Password").fill("disposable-m61-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M61 Browser" } });
  expect(workspace.status()).toBe(201);
  const id = (await workspace.json()).id;
  const project = await page.request.post(api + "/workspaces/" + id + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await page.getByRole("combobox", { name: "Workspace", exact: true }).selectOption(id);
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  await page.getByRole("combobox", { name: "Project for engineering" }).selectOption(projectId);
  const local = page.getByText("Local deployment", { exact: true });
  await local.click();
  await page.getByRole("button", { name: "Compose deployment" }).click();
  await expect(page.getByText("local process", { exact: true })).toBeVisible();
  await expect(page.getByText("executable", { exact: true })).toBeVisible();
  const projectPath = api + "/workspaces/" + id + "/projects/" + projectId;
  const listing = await page.request.get(projectPath + "/local/deployments");
  const [deployment] = await listing.json();
  expect(deployment.status).toBe("PENDING");
  const approved = await page.request.post(projectPath + "/local/deployments/" + deployment.operation_id + "/approve", {
    headers, data: { operation_digest: deployment.digest },
  });
  expect((await approved.json()).status).toBe("QUEUED");
  const fixture = "http://127.0.0.1:8100/__browser_fixture/local-deploy/";
  try {
    await expect.poll(async () => (await page.request.post(fixture + deployment.operation_id + "/tick", { headers })).json(),
      { timeout: 15_000 }).toEqual({ status: "VERIFIED" });
    const health = await page.request.get("http://127.0.0.1:8765/health");
    expect(health.status()).toBe(200);
    expect((await health.json()).service).toBe("lab-sample-app");
    expect((await health.json()).deployment_id).toBeTruthy();
  } finally {
    const cleaned = await page.request.post(projectPath + "/local/deployments/" + deployment.operation_id + "/cleanup", { headers });
    expect((await cleaned.json()).terminated).toBe(true);
  }
  await expect.poll(async () => {
    try { await page.request.get("http://127.0.0.1:8765/health"); return true; } catch { return false; }
  }).toBe(false);
});
