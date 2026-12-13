import { openChat, openSummary, selectChatContext, selectWorkspace, signedInControl } from "./workspace-navigation";
import { expect, Page, test } from "@playwright/test";
import { resolve } from "node:path";

const origin = "http://127.0.0.1:3100";
const api = "http://127.0.0.1:8100/api/v1";
const backend = "http://127.0.0.1:8100";
const headers = { Origin: origin };
const parityDir = process.env.MERCURIVOPS_DESKTOP_PARITY_EVIDENCE;

async function captureParity(page: Page, surface: string) {
  if (!parityDir) return;
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({
    path: resolve(parityDir, "web-" + surface + ".png"),
    animations: "disabled",
    style: "input[type=password], input[type=email], .rail-account strong {visibility:hidden!important}",
  });
}

test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the isolated FastAPI test backend.");

test("governs a Mage pipeline run: connect, agent prepare, approve, worker, receipt, executions, revoke", async ({ page }: { page: Page }) => {
  test.setTimeout(180_000);
  page.setDefaultTimeout(20_000);
  page.setDefaultNavigationTimeout(20_000);
  page.on("pageerror", error => {
    console.log("PAGEERROR " + error.message + "\n" + (error.stack ?? "").slice(0, 1200));
  });
  page.on("console", message => {
    if (message.type() === "error") console.log("CONSOLE_ERROR " + message.text().slice(0, 500));
  });
  page.on("response", response => {
    if (response.status() >= 400 && response.url().includes("/api/v1")) {
      console.log("HTTP_FAIL " + response.status() + " " + new URL(response.url()).pathname);
    }
  });
  const email = `mage-${Date.now()}@example.test`;
  if (parityDir) await page.setViewportSize({ width: 1200, height: 800 });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await captureParity(page, "login");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill(email);
  await page.getByLabel("Password").fill("disposable-mage-browser-password");
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(signedInControl(page)).toBeVisible();

  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "M61.1 Mage fixture" } });
  expect(workspace.status()).toBe(201);
  const base = api + "/workspaces/" + (await workspace.json()).id;
  expect((await page.request.put(base + "/model", { headers, data: { provider: "local" } })).status()).toBe(200);
  const project = await page.request.post(base + "/projects/onboard-url", {
    headers, data: { url: "https://github.com/fixture/runtime-manifest" },
  });
  expect(project.status()).toBe(200);
  const projectId = (await project.json()).project_id;
  await page.reload();
  await selectWorkspace(page, (await workspace.json()).id);

  // Connections: configure, verify, discover, grant read + execution.
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByText("Advanced provider setup", { exact: true }).click();
  await page.getByLabel("Project for Mage connections").selectOption(projectId);
  await page.getByText("Mage connections", { exact: true }).click();
  await page.getByLabel("Mage connection name").fill("Fixture Mage");
  await page.getByLabel("Mage API server").fill("https://mage.example.test");
  await page.getByLabel("Mage API key").fill("fixture-mage-key");
  await page.getByRole("button", { name: "Save Mage connection" }).click();
  await expect(page.getByRole("button", { name: "Verify Mage connection" })).toBeVisible({ timeout: 20_000 });
  await page.getByRole("button", { name: "Verify Mage connection" }).click();
  let connectionId = "";
  await expect.poll(async () => {
    const l = await (await page.request.get(base + "/connections/v31", { headers })).json();
    const c = l.connections.find((item: { provider_id: string; project_id: string }) =>
      item.provider_id === "mage" && item.project_id === projectId);
    connectionId = c?.connection_id ?? "";
    return c?.status ?? "";
  }, { timeout: 20_000 }).toBe("CONNECTED");
  const grant = await page.request.post(base + "/projects/" + projectId + "/mage/connections/" + connectionId + "/grants", {
    headers, data: { resource_id: "p1", permitted_operations: ["mage.pipeline.inspect", "mage.pipeline.runs.list"] },
  });
  expect(grant.status()).toBe(201);
  const execGrant = await page.request.post(base + "/projects/" + projectId + "/mage/connections/" + connectionId + "/execution-grants", {
    headers, data: { pipeline_uuid: "p1" },
  });
  expect(execGrant.status()).toBe(201);
  await page.getByRole("button", { name: "Connected", exact: true }).click();
  await page.getByRole("region", { name: "Connected accounts" })
    .getByRole("button", { name: "Refresh", exact: true }).click();
  await captureParity(page, "connections");

  // Chat: real conversation with the agent runtime (Mode=Execute enables Deep Agents).
  await openChat(page);
  await selectChatContext(page, "project:" + projectId);
  await expect(page.getByRole("textbox", { name: "Message" })).toHaveValue("");
  await captureParity(page, "empty-chat");
  const tools = page.getByRole("button", { name: /^Tools/ });
  await expect(tools).toBeEnabled();
  await tools.click();
  const toolsPanel = page.getByRole("region", { name: "Connected tools" });
  await expect(toolsPanel).toBeVisible();
  const mageToggle = toolsPanel.getByRole("checkbox", { name: /Fixture Mage/ });
  await expect(mageToggle).toBeChecked();
  await expect(toolsPanel.getByText("Included in this conversation").first()).toBeVisible();
  await captureParity(page, "tools");
  await tools.click();
  await expect(toolsPanel).toBeHidden();
  await captureParity(page, "chat");
  await openSummary(page, "Response options");
  await page.getByLabel("Mode").selectOption("execute");
  await page.getByRole("textbox", { name: "Message" }).fill("Inspect and prepare a Mage run");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Reviewed Mage proposal prepared", { exact: false })).toBeVisible({ timeout: 45_000 });
  await page.getByText("Mage operation", { exact: true }).click();
  await expect(page.getByText(/Reviewed proposal/)).toBeVisible({ timeout: 45_000 });
  await captureParity(page, "proposal");
  let executions = await (await page.request.get(base + "/projects/" + projectId + "/mage/executions", { headers })).json();
  expect(executions.operations).toHaveLength(0);

  // Trusted owner approval + durable enqueue through the actual Chat controls.
  await page.getByRole("button", { name: "Approve" }).click();
  await expect(page.getByText("Owner approval recorded.")).toBeVisible({ timeout: 15_000 });
  await page.getByLabel("Mage trigger token").fill("fixture-trigger-token");
  const [enqueueResp] = await Promise.all([
    page.waitForResponse(response => response.request().method() === "POST"
      && /\/mage\/executions\/[^/]+\/enqueue$/.test(new URL(response.url()).pathname)),
    page.getByRole("button", { name: "Enqueue" }).click(),
  ]);
  const enqueueStatus = enqueueResp.status();
  const enqueueBody = await enqueueResp.text();
  expect(enqueueStatus).toBe(201);
  const operationId = (JSON.parse(enqueueBody) as { operation_id: string }).operation_id;
  // Assert the durable operation exists (not just a success message).
  await expect.poll(async () => {
    const res = await (await page.request.get(base + "/projects/" + projectId + "/mage/executions", { headers })).json();
    return res.operations.length;
  }, { timeout: 15_000 }).toBeGreaterThan(0);
  const worker = await page.request.post(backend + "/__fixture/mage-worker", { headers });
  expect(worker.ok()).toBeTruthy();

  await expect.poll(async () => {
    const res = await (await page.request.get(base + "/projects/" + projectId + "/mage/executions", { headers })).json();
    return res.operations[0]?.state ?? "";
  }, { timeout: 30_000 }).toBe("EXECUTED");
  executions = await (await page.request.get(base + "/projects/" + projectId + "/mage/executions", { headers })).json();
  expect(executions.operations[0].verified).toBe(true);
  expect(executions.operations[0].provider_run_id).toBeTruthy();

  // Dedicated Executions surface shows the same operation.
  await openSummary(page, "Workspace tools");
  await page.getByRole("navigation", { name: "Workspace tools" }).getByRole("button", { name: "Executions", exact: true }).click();
  await page.getByLabel("Project for Mage operations").selectOption(projectId);
  await expect(page.getByText(/verified/)).toBeVisible({ timeout: 20_000 });
  await expect(page.getByText(operationId, { exact: false })).toBeVisible({ timeout: 20_000 });
  await captureParity(page, "executions");

  // Projects shows the agent-persisted engineering records and artifact identity.
  await page.getByRole("navigation", { name: "Workspace" }).getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  await page.getByLabel("Project for engineering").selectOption(projectId);
  await expect(page.getByRole("region", { name: "Comparative architecture explorer" }).first()).toBeVisible({ timeout: 25_000 });
  const artifacts = await (await page.request.get(base + "/projects/" + projectId + "/artifacts", { headers })).json();
  expect(artifacts.latest?.bundle_id).toBeTruthy();
  await captureParity(page, "projects");

  if (parityDir) {
    await openSummary(page, "Account");
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    for (const theme of ["light", "dark", "system"]) {
      await page.getByLabel("Appearance").selectOption(theme);
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await captureParity(page, "settings-" + theme);
    }
    await page.getByRole("button", { name: "Knowledge", exact: true }).press("Enter");
    await expect(page.getByRole("heading", { name: "Knowledge", exact: true }).first()).toBeVisible();
    await openSummary(page, "Workspace tools");
    await page.getByRole("button", { name: "Automations", exact: true }).press("Enter");
    await expect(page.getByRole("heading", { name: "Automations", exact: true }).first()).toBeVisible();
    await page.getByRole("button", { name: "New chat", exact: true }).click();
    await page.setViewportSize({ width: 640, height: 550 });
    await page.getByRole("button", { name: "Show navigation", exact: true }).press("Enter");
    await page.getByRole("button", { name: "New chat", exact: true }).press("Enter");
    await expect(page.getByRole("textbox", { name: "Message" })).toBeInViewport();
    await captureParity(page, "compact-chat");
    await page.setViewportSize({ width: 1200, height: 800 });
  }

  // Conversation reload preserves authoritative operation identity cross-surface.
  await page.reload();
  await openSummary(page, "Workspace tools");
  await page.getByRole("navigation", { name: "Workspace tools" }).getByRole("button", { name: "Executions", exact: true }).click();
  await page.getByLabel("Project for Mage operations").selectOption(projectId);
  await expect(page.getByText(operationId, { exact: false })).toBeVisible({ timeout: 25_000 });

  // Revocation via the supported backend effect; confirm current connection state.
  const revoke = await page.request.post(base + "/connections/v31/" + connectionId + "/revoke", { headers });
  expect(revoke.ok()).toBeTruthy();
  const after = await (await page.request.get(base + "/connections/v31", { headers })).json();
  const revoked = after.connections.find((item: { connection_id: string }) => item.connection_id === connectionId);
  expect(revoked?.status).toBe("REVOKED");
  const retained = await (await page.request.get(base + "/projects/" + projectId + "/mage/executions", { headers })).json();
  expect(retained.operations.length).toBeGreaterThan(0);
  // Subsequent invocation is denied after revocation.
  const denied = await page.request.post(base + "/projects/" + projectId + "/mage/executions", {
    headers, data: { connection_id: connectionId, pipeline_uuid: "p1", schedule_id: "7", variables: {} },
  });
  expect([404, 409]).toContain(denied.status());
});
