import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import { openSummary, selectWorkspace } from "./workspace-navigation";

const api = (process.env.MERCURIVOPS_TEST_API_ORIGIN || "http://127.0.0.1:8100") + "/api/v1";
const headers = { Origin: "http://127.0.0.1:3100" };

test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the isolated FastAPI test backend.");

test("selects and revokes GitHub repository reads through actual account routes", async ({ page }) => {
  expect((await page.request.post(api + "/auth/register", { headers,
    data: { email: "github-p3-browser@example.test", password: "disposable-browser-account-password" } })).status()).toBe(201);
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "GitHub P3 fixture" } });
  expect(workspace.status()).toBe(201);
  const base = api + "/workspaces/" + (await workspace.json()).id;
  await page.goto("/");
  await selectWorkspace(page, base.split("/").at(-1)!);
  await page.getByRole("link", { name: "Connectors", exact: true }).click();
  await expect(page.getByRole("button", { name: "Connect Slack", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Connect GitHub", exact: true }).click();
  await page.getByRole("button", { name: "Continue to GitHub", exact: true }).click();
  const authorization = new URL((await page.getByRole("link", { name: "Open GitHub sign-in" }).getAttribute("href"))!);
  const callback = new URL(authorization.searchParams.get("redirect_uri")!);
  callback.searchParams.set("state", authorization.searchParams.get("state")!);
  callback.searchParams.set("code", "controlled-github-browser-code");
  expect((await page.request.get(callback.href)).status()).toBe(200);
  const accounts = page.getByRole("region", { name: "Connected accounts" });
  await expect(accounts.getByText("github-fixture-engineer", { exact: true })).toBeVisible();
  await accounts.getByRole("button", { name: "Manage", exact: true }).click();
  const resources = page.getByRole("region", { name: "GitHub repository access" });
  await resources.getByRole("combobox", { name: "GitHub account or organization" }).selectOption({ label: "fixture" });
  await expect(resources.getByText("fixture/repository", { exact: true })).toBeVisible();
  const account = (await (await page.request.get(base + "/connections/v31")).json()).connections[0];
  const file = base + "/connections/v31/" + account.connection_id + "/github/repositories/file";
  const body = { installation_id: 9, repository_id: 31, path: "app.py", commit: "a".repeat(40) };
  expect((await page.request.post(file, { headers, data: body })).status()).toBe(403);
  await resources.getByRole("button", { name: "Allow read access", exact: true }).click();
  await expect(resources.getByText("Read granted", { exact: true })).toBeVisible();
  const read = await page.request.post(file, { headers, data: body });
  expect(read.status()).toBe(200);
  expect((await read.json()).blob_sha).toBe("ce013625030ba8dba906f756967f9e9ca394464a");
  if (process.env.MERCURIVOPS_UI_EVIDENCE) {
    await mkdir(process.env.MERCURIVOPS_UI_EVIDENCE, { recursive: true });
    await page.screenshot({ path: resolve(process.env.MERCURIVOPS_UI_EVIDENCE, "github-repository-access.png"), animations: "disabled", fullPage: true });
  }
  await resources.getByRole("button", { name: "Remove read access", exact: true }).click();
  await expect(resources.getByText("Read granted", { exact: true })).toHaveCount(0);
  expect((await page.request.post(file, { headers, data: body })).status()).toBe(403);
  await accounts.getByRole("button", { name: "Connect another GitHub account", exact: true }).click();
  await page.getByRole("button", { name: "Continue to GitHub", exact: true }).click();
  const secondAuthorization = new URL((await page.getByRole("link", { name: "Open GitHub sign-in" }).getAttribute("href"))!);
  const secondCallback = new URL(secondAuthorization.searchParams.get("redirect_uri")!);
  secondCallback.searchParams.set("state", secondAuthorization.searchParams.get("state")!);
  secondCallback.searchParams.set("code", "controlled-github-second-account");
  expect((await page.request.get(secondCallback.href)).status()).toBe(200);
  await expect(accounts.getByText("github-secondary-engineer", { exact: true })).toBeVisible();
  await expect(accounts.getByText("2 verified", { exact: true })).toBeVisible();
  await accounts.locator(".account-card").filter({ has: page.getByText("github-fixture-engineer", { exact: true }) })
    .getByRole("button", { name: "Disconnect", exact: true }).click();
  await expect(accounts.getByText("Revoked", { exact: true })).toBeVisible();
  await expect(accounts.getByText("1 verified", { exact: true })).toBeVisible();
  expect((await page.request.post(file, { headers, data: body })).status()).toBe(404);
});

test("connects a GitLab account through the callback, uses it in Chat, and disconnects it", async ({ page }) => {
  expect((await page.request.post(api + "/auth/register", { headers,
    data: { email: "browser-account@example.test", password: "disposable-browser-account-password" } })).status()).toBe(201);
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "Account fixture" } });
  expect(workspace.status()).toBe(201);
  const workspaceId = (await workspace.json()).id;
  expect((await page.request.put(api + "/workspaces/" + workspaceId + "/model", {
    headers, data: { provider: "local" },
  })).status()).toBe(200);
  await page.goto("/");
  await selectWorkspace(page, workspaceId);
  await page.getByRole("link", { name: "Connectors", exact: true }).click();
  await page.getByRole("button", { name: "Connect GitLab", exact: true }).click();
  await page.getByRole("button", { name: "Continue to GitLab", exact: true }).click();
  const authorization = new URL((await page.getByRole("link", { name: "Open GitLab sign-in" }).getAttribute("href"))!);
  expect(authorization.origin + authorization.pathname).toBe("https://gitlab.com/oauth/authorize");
  expect(authorization.searchParams.get("code_challenge_method")).toBe("S256");
  // Exercise the actual FastAPI callback and token broker against the controlled provider transport.
  const callback = new URL(authorization.searchParams.get("redirect_uri")!);
  callback.searchParams.set("state", authorization.searchParams.get("state")!);
  callback.searchParams.set("code", "controlled-browser-callback");
  const callbackResult = await page.request.get(callback.href);
  expect(callbackResult.status()).toBe(200);
  expect(await callbackResult.text()).toContain("Authorization received");
  const accounts = page.getByRole("region", { name: "Connected accounts" });
  await expect(page.getByRole("heading", { name: "Connectors", exact: true })).toBeVisible();
  await expect(accounts.getByText("fixture-engineer", { exact: true })).toBeVisible();
  await expect(accounts.getByText("1 verified", { exact: true })).toBeVisible();
  if (process.env.MERCURIVOPS_UI_EVIDENCE) {
    await mkdir(process.env.MERCURIVOPS_UI_EVIDENCE, { recursive: true });
    await page.screenshot({ path: resolve(process.env.MERCURIVOPS_UI_EVIDENCE, "connectors-verified.png"), animations: "disabled" });
  }
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByRole("button", { name: /^Tools/ }).click();
  await expect(page.getByRole("checkbox", { name: /fixture-engineer.*Project list/ })).toBeChecked();
  await page.getByRole("textbox", { name: "Message" }).fill("List my connected GitLab projects");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("log").getByText("GitLab projects: delivery/example-api")).toBeVisible();
  await page.getByRole("link", { name: "Connectors", exact: true }).click();
  await page.getByRole("button", { name: "Connected", exact: true }).click();
  await accounts.getByRole("button", { name: "Disconnect", exact: true }).click();
  await expect(accounts.getByText("Revoked", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByRole("button", { name: /^Tools/ }).click();
  await expect(page.getByRole("checkbox", { name: /fixture-engineer.*Project list/ })).toHaveCount(0);
});

test("uses connected GitHub repository context in Chat, shares, creates optional project, and revokes", async ({ page }) => {
  expect((await page.request.post(api + "/auth/register", { headers,
    data: { email: "browser-context@example.test", password: "disposable-browser-account-password" } })).status()).toBe(201);
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "Context fixture" } });
  expect(workspace.status()).toBe(201);
  const workspaceId = (await workspace.json()).id;
  expect((await page.request.put(api + "/workspaces/" + workspaceId + "/model", {
    headers, data: { provider: "local" },
  })).status()).toBe(200);
  await page.goto("/");
  await selectWorkspace(page, workspaceId);
  await page.getByRole("link", { name: "Connectors", exact: true }).click();
  await page.getByRole("button", { name: "Connect GitHub", exact: true }).click();
  await page.getByRole("button", { name: "Continue to GitHub", exact: true }).click();
  const authorization = new URL((await page.getByRole("link", { name: "Open GitHub sign-in" }).getAttribute("href"))!);
  const callback = new URL(authorization.searchParams.get("redirect_uri")!);
  callback.searchParams.set("state", authorization.searchParams.get("state")!);
  callback.searchParams.set("code", "controlled-browser-callback");
  expect((await page.request.get(callback.href)).status()).toBe(200);

  const accounts = page.getByRole("region", { name: "Connected accounts" });
  await accounts.getByRole("button", { name: "Manage", exact: true }).click();
  const repoRegion = page.getByRole("region", { name: "GitHub repository access" });
  await repoRegion.getByLabel("GitHub account or organization").selectOption("9");
  await repoRegion.getByRole("button", { name: "Allow read access" }).click();
  await expect(repoRegion.getByText("Read granted", { exact: true })).toBeVisible();

  // Exercise sharing UI (Organization scope + revoke)
  await repoRegion.getByLabel("Authorized repository").selectOption("github-repository:9:31");
  await repoRegion.getByLabel("Sharing scope").selectOption("ORGANIZATION");
  await repoRegion.getByRole("button", { name: "Share access", exact: true }).click();
  await expect(repoRegion.getByText(/ORGANIZATION: workspace:/)).toBeVisible();
  await repoRegion.locator("li", { hasText: /ORGANIZATION: workspace:/ }).getByRole("button", { name: "Revoke share", exact: true }).click();
  await expect(repoRegion.getByText(/ORGANIZATION: workspace:/)).toHaveCount(0);

  // Use connected repository in General Chat without a project, then save to optional project
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Project context").click();
  const ctxSelect = page.getByLabel("Chat context");
  await expect(ctxSelect).toContainText("fixture/repository");
  const optValue = await ctxSelect.locator("option", { hasText: "fixture/repository" }).first().getAttribute("value");
  await ctxSelect.selectOption(optValue!);

  await page.getByLabel("Project context").click();
  await page.getByPlaceholder("Optional new project name").fill("P3 Context Project");
  await page.getByRole("button", { name: "Save to new project", exact: true }).click();
  await page.waitForTimeout(300);
  await page.reload();
  await selectWorkspace(page, workspaceId);
  await page.getByRole("link", { name: "Projects", exact: true }).click();
  await expect(page.getByRole("heading", { name: "P3 Context Project" })).toBeVisible();

  if (process.env.MERCURIVOPS_UI_EVIDENCE) {
    await mkdir(process.env.MERCURIVOPS_UI_EVIDENCE, { recursive: true });
    await page.screenshot({ path: resolve(process.env.MERCURIVOPS_UI_EVIDENCE, "p3-contextual-chat.png"), animations: "disabled" });
  }
});

test("triggers in-chat AUTH_REQUIRED interrupt for unconnected GitHub CI and resumes after authorization", async ({ page }) => {
  expect((await page.request.post(api + "/auth/register", { headers,
    data: { email: "browser-composio@example.test", password: "disposable-browser-account-password" } })).status()).toBe(201);
  const workspace = await page.request.post(api + "/workspaces", { headers, data: { name: "Composio CI fixture" } });
  expect(workspace.status()).toBe(201);
  const workspaceId = (await workspace.json()).id;
  expect((await page.request.put(api + "/workspaces/" + workspaceId + "/model", {
    headers, data: { provider: "local" },
  })).status()).toBe(200);
  await page.goto("/");
  await selectWorkspace(page, workspaceId);

  await page.getByRole("textbox", { name: "Message" }).fill("Investigate why my latest GitHub CI run failed");
  const chatResponsePromise = page.waitForResponse(r => r.url().endsWith("/chat") && r.request().method() === "POST");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  const chatSse = await (await chatResponsePromise).text();
  const attemptMatch = chatSse.match(/"attempt_id":\s*"([^"]+)"/);
  expect(attemptMatch).toBeTruthy();
  const attemptId = attemptMatch![1];

  const authCard = page.getByRole("region", { name: "In-chat authorization required" });
  await expect(authCard).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop run" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Send", exact: true })).toBeVisible();
  const authHref = await authCard.getByRole("link", { name: "Authorize github" }).getAttribute("href");
  expect(authHref).toContain("https://backend.composio.dev/connect/");

  const comp = await page.request.post(`${api}/workspaces/${workspaceId}/managed-integrations/attempts/${attemptId}/complete`, { headers });
  expect(comp.status()).toBe(200);
  const connId = (await comp.json()).connection_id;
  const grant = await page.request.post(`${api}/workspaces/${workspaceId}/managed-integrations/${connId}/repositories/grant`, {
    headers,
    data: { repository_full_name: "fixture/repository" },
  });
  expect(grant.status()).toBe(201);

  // Automatic continuation resumes the suspended LangGraph checkpoint without clicking Continue investigation
  await expect(page.getByRole("log").getByText(/CI Investigation for fixture\/repository/)).toBeVisible({ timeout: 10000 });
  await expect(authCard).toBeHidden();

  // Executions view shows recent Chat runs without requiring an indexed repository
  await page.getByRole("link", { name: /^Activity/ }).click();
  await expect(page.getByRole("heading", { name: "Recent Chat & agent executions" })).toBeVisible();
  // The chat is listed under its short title, and the run is in the history.
  await expect(page.getByRole("link", { name: "Investigate why my latest GitHub CI", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Recent Chat executions" }).getByRole("listitem").first()).toBeVisible();
});
