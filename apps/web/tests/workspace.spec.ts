import { openSummary, selectChatContext } from "./workspace-navigation";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

const commit = "ac".repeat(20);
const github = { connector_id: "github", name: "GitHub repository", description: "Read indexed metadata",
  operations: [{ name: "Snapshot inventory" }] };
const directProviders = [
  { provider_id: "github", display_name: "GitHub", category: "Development",
    description: "Work with repositories, issues, and pull requests.",
    auth_hint: "GitHub App or scoped personal access token", canonical_auth_strategy: "github_app",
    allowed_auth_strategies: ["github_app"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: false, placeholder: "e.g. org/repo" } } },
  { provider_id: "gitlab", display_name: "GitLab", category: "Development",
    description: "Investigate projects and delivery pipelines.",
    auth_hint: "Scoped API token", canonical_auth_strategy: "api_token",
    allowed_auth_strategies: ["api_token"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: false, placeholder: "e.g. project/path" } } },
  { provider_id: "jenkins", display_name: "Jenkins", category: "Development",
    description: "Investigate builds and delivery pipelines.",
    auth_hint: "Jenkins API token", canonical_auth_strategy: "jenkins_api_token",
    allowed_auth_strategies: ["jenkins_api_token"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: false, placeholder: "e.g. controller URL or job/CI" } } },
  { provider_id: "azure_devops", display_name: "Azure DevOps", category: "Development",
    description: "Work with builds and Azure Pipelines.",
    auth_hint: "Scoped API token", canonical_auth_strategy: "api_token",
    allowed_auth_strategies: ["api_token"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: false, placeholder: "e.g. organization/project" } } },
  { provider_id: "container_registry", display_name: "Container registry", category: "Cloud",
    description: "Work with images and container registries.",
    auth_hint: "Registry credential", canonical_auth_strategy: "api_token",
    allowed_auth_strategies: ["api_token"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: false, placeholder: "e.g. registry/team/repo" } } },
  { provider_id: "ssh", display_name: "SSH server", category: "Infrastructure",
    description: "Verify and work with a trusted server.",
    auth_hint: "Key or password", canonical_auth_strategy: "api_token",
    allowed_auth_strategies: ["api_token"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: true, required: true, placeholder: "Stored in broker" },
      resource: { supported: true, required: true, placeholder: "e.g. host:/absolute/path" } } },
  { provider_id: "local_agent", display_name: "Local agent", category: "Infrastructure",
    description: "Pair a device for approved local operations.",
    auth_hint: "Device enrollment", canonical_auth_strategy: "device_enrollment",
    allowed_auth_strategies: ["device_enrollment"], route: "LOCAL_AGENT",
    fields: { secret: { supported: false, required: false, placeholder: "" },
      resource: { supported: false, required: false, placeholder: "" } } },
  { provider_id: "mcp", display_name: "Custom MCP server", category: "Custom MCP",
    description: "Connect a reviewed server and its tools.",
    auth_hint: "Reviewed MCP transport", canonical_auth_strategy: "reviewed_mcp_stdio",
    allowed_auth_strategies: ["reviewed_mcp_stdio"], route: "DIRECT_PROVIDER",
    fields: { secret: { supported: false, required: false, placeholder: "" },
      resource: { supported: false, required: false, placeholder: "" } } },
];

test.beforeEach(async ({ page }) => {
  let instance: { id: string; repository_id: string; repository_name: string; status: "active" | "revoked";
    last_verified_at: number } | null = null;
  await page.route("http://127.0.0.1:8100/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(/^\/api\/v1/, "");
    const headers = {
      "access-control-allow-origin": "http://127.0.0.1:3100",
      "access-control-allow-credentials": "true",
      "access-control-allow-headers": "Content-Type",
      "access-control-allow-methods": "GET, POST, OPTIONS",
    };
    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers });
      return;
    }
    if (path === "/workspaces/work/chat" && request.method() === "POST") {
      const interrupted = request.postDataJSON()?.question === "Interrupted fixture";
      const paused = request.postDataJSON()?.question === "Provider pause fixture";
      await route.fulfill({ status: 200, headers, contentType: "text/event-stream",
        body: interrupted ? 'event: delta\ndata: "Partial fixture response."\n\n'
          : paused ? 'event: interrupt\ndata: {"payload":{"reason":"provider_rate_limit"}}\n\nevent: done\ndata: {}\n\n'
          : 'event: delta\ndata: "CI review fixture reply."\n\nevent: done\ndata: {}\n\n' });
      return;
    }
    if (request.method() === "POST" && /^\/workspaces\/work\/connectors\/github\/repo\/(connect|revoke)$/.test(path)) {
      instance = { id: "connector", repository_id: "repo", repository_name: "example/project",
        last_verified_at: 1796500000, status: path.endsWith("/revoke") ? "revoked" : "active" };
      await route.fulfill({ status: 200, headers, json: instance });
      return;
    }
    if (path.endsWith("/inventory") && instance?.status !== "active") {
      await route.fulfill({ status: 403, headers, json: { detail: "Inventory connector inactive." } });
      return;
    }
    const data: Record<string, object> = {
      "/auth/methods": { password: true, github: true, oidc: false },
      "/workspaces/work/model/readiness": { state: "LOCAL_EVIDENCE", reason: "Explicit fixture evidence mode", ready_to_attempt: true,
        externally_verified: false, effective_provider: "local", effective_model: "mercurivops-local-evidence", tool_calling: true },
      "/me": { name: "Test operator", github: true },
      "/workspaces": [{ id: "work", name: "Test workspace", role: "owner", organization_id: "org" }],
      "/workspaces/work/repositories": [{ id: "repo", name: "example/project", commit,
        needs_index: false, partial: false, index_epoch: 1 }],
      "/workspaces/work/chat": [],
      "/workspaces/work/conversations": [],
      "/workspaces/work/conversation-history": { items: [{
        id: "older-thread", title: "Release notes review", project_id: null, repository_id: null, updated_at: 1796500000,
      }], next_cursor: null },
      "/workspaces/work/conversations/older-thread/messages": {
        items: [{ role: "user", content: "Review the old release" }], next_cursor: null,
      },
      "/workspaces/work/conversations/reconciliation-fixture/messages": { items: [], next_cursor: null },
      "/workspaces/work/conversations/reconciliation-fixture/commands": [],
      "/workspaces/work/conversations/reconciliation-fixture/connector-receipts": [],
      "/workspaces/work/conversations/reconciliation-fixture": {
        id: "reconciliation-fixture", title: "Controlled reconciliation", project_id: "local-fixture", repository_id: null,
      },
      "/workspaces/work/conversations/reconciliation-fixture/operations": [{
        id: "controlled-operation", device_id: "device-fixture", device_name: "Fixture worker",
        project_id: "local-fixture", connector_instance_id: "device-fixture", status: "RECONCILIATION_REQUIRED",
        operation_digest: "a".repeat(64), capability_id: "local-agent.workspace.patch", risk: "R2",
        execution_workspace_id: "controlled-copy", source_snapshot: "b".repeat(64), expires_at: 1796500000,
        limits: { files: 10, bytes: 65536 }, edits: [], can_approve: false,
        result: { reason: "Controlled fixture simulating unavailable mutation evidence." },
      }],
      "/workspaces/work/projects": [{ id: "proj-tools", name: "Tools project" }],
      "/workspaces/work/model": { provider: "local", model: "", providers: [
        { id: "local", label: "Local evidence", has_key: false, server_key: false, default_model: "" },
      ] },
      "/workspaces/work/routes": { routes: [] },
      "/workspaces/work/devices": [],
      "/workspaces/work/research/providers": { providers: [] },
      "/workspaces/work/connectors/catalog": [github],
      "/workspaces/work/account-authorization": { github: true, gitlab: false },
      "/workspaces/work/account-resources": [],
      "/workspaces/work/managed-integrations/catalog": { configured: false, toolkits: [] },
      "/workspaces/work/runs": [],
      "/workspaces/work/connections/v31": { connections: [{
        connection_id: "conn_tools", provider_id: "aws", display_name: "Tools AWS",
        project_id: "proj-tools", ownership_scope: "PROJECT", status: "CONNECTED",
        authorized_resources: ["vpc-0123456789abcdef0"],
        aws_role: { account_id: "123456789012", region: "us-east-1" },
      }] },
      "/workspaces/work/connections/v31/providers": { providers: directProviders },
      "/workspaces/work/connections/v31/mcp": { servers: [] },
      "/workspaces/work/connectors/instances": instance ? [instance] : [],
      "/workspaces/work/connectors/github/repo/inventory": { commit, indexed_files: 2, coverage_partial: true,
        paths: [".github/workflows/ci.yml", "README.md"] },
    };
    await route.fulfill({ status: data[path] ? 200 : 404, headers,
      json: data[path] ?? { detail: "Unrecognized fixture route" } });
  });
});

test("renders the reference chat layout and one searchable Connectors destination", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "What can I help with?" })).toBeVisible();
  const composer = page.getByRole("textbox", { name: "Message" });
  await expect(composer).toHaveAttribute("placeholder", "Ask anything");
  await expect(page.getByRole("button", { name: "Search chats" })).toBeVisible();
  const connectors = page.getByRole("navigation", { name: "Workspace", exact: true })
    .getByRole("button", { name: "Connectors", exact: true });
  await expect(connectors).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Workspace", exact: true }).getByRole("button", { name: "Apps", exact: true })).toHaveCount(0);
  await expect(page.getByLabel("Mode")).toBeHidden();
  await expect(page.getByLabel("Chat context")).toBeHidden();
  const evidence = process.env.MERCURIVOPS_UI_EVIDENCE;
  if (evidence) {
    await mkdir(evidence, { recursive: true });
    await page.screenshot({ path: resolve(evidence, "chat-desktop.png"), animations: "disabled" });
  }
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Connectors", exact: true })).toBeVisible();
  await expect(page.getByRole("article", { name: "GitHub", exact: true })).toBeVisible();
  if (evidence) await page.screenshot({ path: resolve(evidence, "connectors-discover.png"), animations: "disabled" });
  await page.getByRole("button", { name: "Custom app" }).click();
  await expect(page.getByLabel("MCP server name")).toBeFocused();
  await page.getByRole("searchbox", { name: "Search connectors" }).fill("GitLab");
  await expect(page.getByRole("article")).toHaveCount(1);
  await page.getByRole("button", { name: "Connect GitLab", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Connect GitLab" })).toContainText("platform administrator");
  await expect(page.getByRole("button", { name: "Continue to GitLab" })).toHaveCount(0);
  await page.getByRole("button", { name: "Cancel", exact: true }).click();
  await page.getByRole("button", { name: "Connected", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Connectors", exact: true })).toBeVisible();
  await expect(page.getByRole("region", { name: "Connected accounts" })).toContainText("Tools AWS");
  await expect(page.getByRole("region", { name: "Discover connectors" })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("region", { name: "Connected accounts" })).toContainText("Tools AWS");
  if (evidence) await page.screenshot({ path: resolve(evidence, "connectors-desktop.png"), animations: "disabled" });
  await page.getByRole("button", { name: "New chat" }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(composer).toBeInViewport();
  if (evidence) await page.screenshot({ path: resolve(evidence, "chat-mobile.png"), animations: "disabled" });
});

test("keeps an active prompt and progress in the transcript and drafts a follow-up", async ({ page }) => {
  let release!: () => void;
  const waiting = new Promise<void>(resolveRequest => { release = resolveRequest; });
  await page.route("**/api/v1/workspaces/work/chat", async route => {
    if (route.request().method() !== "POST") return route.fallback();
    await waiting;
    await route.fulfill({ status: 200, contentType: "text/event-stream", headers: {
      "access-control-allow-origin": "http://127.0.0.1:3100", "access-control-allow-credentials": "true",
    }, body: 'event: delta\ndata: "The fixture review is ready."\n\nevent: done\ndata: {}\n\n' });
  });
  await page.goto("/");
  const message = page.getByRole("textbox", { name: "Message" });
  await message.fill("Review my deployment");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  try {
    const transcript = page.getByRole("log");
    await expect(transcript.getByText("Review my deployment", { exact: true })).toBeVisible();
    await expect(transcript.getByRole("status")).toHaveText("Working on your request…");
  } finally { release(); }
  await expect(page.getByText("The fixture review is ready.")).toBeVisible();
  await expect(page.getByRole("log").getByText("Review my deployment", { exact: true })).toHaveCount(1);
  await page.getByText("Suggested next steps", { exact: true }).click();
  await page.getByRole("button", { name: "Ask for next steps" }).click();
  await expect(message).toHaveValue("What should I do next based on your last response?");
  await expect(message).toBeFocused();
});

test("opens a saved chat outside the sidebar recents from searchable history", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "Search chats", exact: true }).click();
  const search = page.getByRole("searchbox", { name: "Search by title" });
  await Promise.all([
    page.waitForRequest(request => new URL(request.url()).searchParams.get("q") === "Release"),
    search.fill("Release"),
  ]);
  await page.getByRole("button", { name: "Release notes review" }).click();
  await expect(page.getByText("Review the old release")).toBeVisible();
  await expect(page).toHaveURL(/conversation=older-thread/);
});

test("streams chat and reads authorized inventory through the connections tab", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Chat", exact: true })).toBeVisible();
  await page.locator("textarea").fill("Review the CI workflow");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("CI review fixture reply.")).toBeVisible();
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByText("Advanced settings", { exact: true }).click();
  await page.getByLabel("Repository", { exact: true }).selectOption("repo");
  await expect(page.getByText("Inventory connector inactive")).toBeVisible();
  await page.getByRole("button", { name: "Enable inventory" }).click();
  await page.getByRole("button", { name: "Snapshot inventory" }).click();
  await expect(page.getByText(".github/workflows/ci.yml", { exact: true })).toBeVisible();
  await expect(page.getByText(/Partial snapshot/)).toBeVisible();
  await page.getByRole("button", { name: "Revoke inventory access" }).click();
  await expect(page.getByText("Inventory connector revoked")).toBeVisible();
  await expect(page.getByRole("button", { name: "Snapshot inventory" })).toHaveCount(0);
  await expect(page.getByText(".github/workflows/ci.yml", { exact: true })).toHaveCount(0);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Connectors", exact: true })).toBeVisible();
  await page.getByText("Advanced settings", { exact: true }).click();
  await page.getByLabel("Repository", { exact: true }).selectOption("repo");
  await expect(page.getByRole("button", { name: "Reconnect inventory" })).toBeVisible();
});

test("keeps settings keyboard-reachable and restores dark theme on a phone viewport", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByRole("button", { name: "Show navigation" }).click();
  await openSummary(page, "Account");
  await page.getByRole("button", { name: "Settings", exact: true }).press("Enter");
  await page.getByLabel("Appearance").selectOption("dark");
  await expect(page.locator("html")).toHaveCSS("color-scheme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  const layout = await page.locator("body").evaluate(body => ({ width: body.clientWidth, scroll: body.scrollWidth }));
  expect(layout.scroll).toBeLessThanOrEqual(layout.width);
});

test("follows system appearance and keeps the keyboard composer visible at four sizes", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => {
    if (message.type() === "error") errors.push(message.text());
  });
  await page.emulateMedia({ colorScheme: "light" });
  await page.goto("/");
  const composer = page.getByRole("textbox", { name: "Message" });
  await expect(composer).toBeVisible();
  const skip = page.getByRole("link", { name: "Skip to workspace content" });
  await page.keyboard.press("Tab");
  await expect(skip).toBeFocused();
  await expect(skip).toHaveCSS("clip-path", "none");
  const light = await page.locator("body").evaluate(body => getComputedStyle(body).backgroundColor);
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(page.locator("body")).not.toHaveCSS("background-color", light);
  for (const viewport of [{ width: 1440, height: 900 }, { width: 1280, height: 800 },
    { width: 768, height: 1024 }, { width: 390, height: 844 }]) {
    await page.setViewportSize(viewport);
    await composer.focus();
    await expect(composer).toBeFocused();
    await expect(composer).toHaveCSS("outline-style", "solid");
    await expect(composer).toBeInViewport();
    const dimensions = await page.locator("body").evaluate(body => ({ width: body.clientWidth, scroll: body.scrollWidth }));
    expect(dimensions.scroll).toBeLessThanOrEqual(dimensions.width);
  }
  expect(errors).toEqual([]);
});

test("recovers from an interrupted stream and presents controlled reconciliation without an approval action", async ({ page }) => {
  await page.goto("/");
  const message = page.getByRole("textbox", { name: "Message" });
  await message.fill("Interrupted fixture");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByRole("alert").filter({ hasText: "The response ended before completion." })).toBeVisible();
  await expect(message).toHaveValue("Interrupted fixture");
  await message.fill("Retry after interruption");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("CI review fixture reply.")).toBeVisible();
  await expect(message).toHaveValue("");
  await message.fill("Provider pause fixture");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await openSummary(page, null, 'summary:text-matches("^Activity")');
  await expect(page.getByText("Model provider paused this run.")).toBeVisible();
  await page.goto("/?conversation=reconciliation-fixture");
  await expect(page.getByText("Reconciliation required", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve exact changes" })).toHaveCount(0);
  if (process.env.MERCURIVOPS_CAPTURE_UI === "1" && process.env.MERCURIVOPS_UI_EVIDENCE) {
    const dir = resolve(process.env.MERCURIVOPS_UI_EVIDENCE);
    await mkdir(dir, { recursive: true });
    await page.screenshot({ path: resolve(dir, "controlled-reconciliation.png"), fullPage: true });
  }
});

test("selects and excludes a connected tool for a conversation", async ({ page }) => {
  await page.goto("/");
  await selectChatContext(page, "project:proj-tools");
  const tools = page.getByRole("button", { name: /^Tools/ });
  await expect(tools).toBeEnabled();
  await tools.click();
  const panel = page.getByRole("region", { name: "Connected tools" });
  await expect(panel.getByText("Tools AWS")).toBeVisible();
  const toggle = panel.getByRole("checkbox", { name: /Tools AWS/ });
  await expect(toggle).toBeChecked();
  await toggle.uncheck();
  await expect(toggle).not.toBeChecked();
  await expect(panel.getByText("Excluded for this conversation")).toBeVisible();
  await toggle.check();
  await expect(panel.getByText("Included in this conversation")).toBeVisible();
});

test("shows only the configured organization sign-in method", async ({ page }) => {
  const headers = { "access-control-allow-origin": "http://127.0.0.1:3100", "access-control-allow-credentials": "true" };
  await page.route("**/api/v1/me", route => route.fulfill({ status: 401, headers, json: { detail: "Sign in to continue." } }));
  await page.route("**/api/v1/auth/methods", route => route.fulfill({ headers, json: { password: false, github: false, oidc: true } }));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in", exact: true })).toBeVisible();
  const button = page.getByRole("button", { name: "Continue with organization sign-in" });
  await expect(button).toBeVisible();
  await expect(button.locator("..")).toHaveAttribute("method", "post");
  await expect(button.locator("..")).toHaveAttribute("action", "http://127.0.0.1:8100/api/v1/auth/oidc/start");
  await expect(page.getByLabel("Work email")).toHaveCount(0);
  await expect(page.getByRole("link", { name: "Continue with GitHub App" })).toHaveCount(0);
});

test("requires sign-in again when an authenticated workspace request is rejected", async ({ page }) => {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  await page.route("**/api/v1/workspaces/work/conversation-history?*", async route => {
    await gate;
    await route.fulfill({ status: 401, headers: { "access-control-allow-origin": "http://127.0.0.1:3100",
      "access-control-allow-credentials": "true" }, json: { detail: "Sign in to continue." } });
  });
  await page.goto("/?view=history");
  await expect(page.getByRole("region", { name: "Saved conversations" })).toBeVisible();
  release();
  await expect(page.getByRole("heading", { name: "Sign in", exact: true })).toBeVisible();
  await expect(page.getByText("Your session ended. Sign in to continue.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Saved conversations" })).toHaveCount(0);
});

test("keeps sign-in unavailable when configured methods cannot be loaded", async ({ page }) => {
  const headers = { "access-control-allow-origin": "http://127.0.0.1:3100", "access-control-allow-credentials": "true" };
  await page.route("**/api/v1/me", route => route.fulfill({ status: 401, headers, json: { detail: "Sign in to continue." } }));
  await page.route("**/api/v1/auth/methods", route => route.fulfill({ status: 503, headers, json: { detail: "Unavailable" } }));
  await page.goto("/");
  await expect(page.getByText("Sign-in options are unavailable.", { exact: false })).toBeVisible();
  await expect(page.getByLabel("Password", { exact: true })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Continue with organization sign-in" })).toHaveCount(0);
});

test("sends provider-derived auth strategies and provider-appropriate fields from the self-service form", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto("/");
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByText("Advanced settings", { exact: true }).click();
  const region = page.getByRole("region", { name: "Self-service provider connections" });
  const providerSelect = region.getByLabel("Provider");
  await expect(providerSelect.locator("option")).toHaveCount(directProviders.length);

  await providerSelect.selectOption("gitlab");
  await region.getByLabel("Connection label").fill("GitLab fixture");
  await region.getByLabel("Resource").fill("acme/platform");
  await region.getByLabel("Scoped token").fill("glpat-fixture-token");
  const gitlabPost = page.waitForRequest(request => request.method() === "POST" &&
    new URL(request.url()).pathname.endsWith("/workspaces/work/connections/v31"));
  await region.getByRole("button", { name: "Connect account" }).click();
  const gitlabPayload = (await gitlabPost).postDataJSON() as Record<string, unknown>;
  expect(gitlabPayload.provider_id).toBe("gitlab");
  expect(gitlabPayload.auth_strategy).toBe("api_token");
  expect(gitlabPayload.auth_strategy).not.toBe("github_app");
  expect(gitlabPayload.route).toBe("DIRECT_PROVIDER");
  expect(gitlabPayload.secret).toBe("glpat-fixture-token");
  expect(gitlabPayload.resources).toEqual(["acme/platform"]);
  await expect(region.getByLabel("Connection label")).toHaveValue("");

  await providerSelect.selectOption("jenkins");
  await region.getByLabel("Connection label").fill("Jenkins fixture");
  await region.getByLabel("Resource").fill("job/CI");
  await region.getByLabel("Scoped token").fill("jenkins-fixture-token");
  const jenkinsPost = page.waitForRequest(request => request.method() === "POST" &&
    new URL(request.url()).pathname.endsWith("/workspaces/work/connections/v31"));
  await region.getByRole("button", { name: "Connect account" }).click();
  const jenkinsPayload = (await jenkinsPost).postDataJSON() as Record<string, unknown>;
  expect(jenkinsPayload.provider_id).toBe("jenkins");
  expect(jenkinsPayload.auth_strategy).toBe("jenkins_api_token");
  expect(jenkinsPayload.secret).toBe("jenkins-fixture-token");
  expect(jenkinsPayload.resources).toEqual(["job/CI"]);
  await expect(region.getByLabel("Connection label")).toHaveValue("");

  await providerSelect.selectOption("local_agent");
  await expect(region.getByLabel("Resource")).toHaveCount(0);
  await expect(region.getByLabel("Scoped token")).toHaveCount(0);
  await region.getByLabel("Connection label").fill("Local fixture");
  const localPost = page.waitForRequest(request => request.method() === "POST" &&
    new URL(request.url()).pathname.endsWith("/workspaces/work/connections/v31"));
  await region.getByRole("button", { name: "Connect account" }).click();
  const localPayload = (await localPost).postDataJSON() as Record<string, unknown>;
  expect(localPayload.provider_id).toBe("local_agent");
  expect(localPayload.auth_strategy).toBe("device_enrollment");
  expect(localPayload.route).toBe("LOCAL_AGENT");
  expect(localPayload).not.toHaveProperty("secret");
  expect(localPayload).not.toHaveProperty("resources");
  expect(errors).toEqual([]);
});

test("sends metadata-derived strategy and fields from the focused account dialog", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", error => errors.push(error.message));
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  await page.goto("/");
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByRole("button", { name: "Connect Azure DevOps", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Configure Azure DevOps" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel("Account name")).toBeVisible();
  await expect(dialog.getByLabel("Ownership").locator("option"))
    .toHaveText(["Personal (only me)", "Project", "Organization"]);
  await expect(dialog.getByLabel(/^Project/)).toBeVisible();
  await dialog.getByLabel("Account name").fill("Azure DevOps fixture");
  await dialog.getByLabel("Authorized resource").fill("acme/project");
  await dialog.getByLabel("Scoped credential").fill("ado-fixture-token");
  const accountPost = page.waitForRequest(request => request.method() === "POST" &&
    new URL(request.url()).pathname.endsWith("/workspaces/work/connections/v31"));
  await dialog.getByRole("button", { name: "Connect account" }).click();
  const payload = (await accountPost).postDataJSON() as Record<string, unknown>;
  expect(payload.provider_id).toBe("azure_devops");
  expect(payload.auth_strategy).toBe("api_token");
  expect(payload.auth_strategy).not.toBe("github_app");
  expect(payload.route).toBe("DIRECT_PROVIDER");
  expect(payload.secret).toBe("ado-fixture-token");
  expect(payload.resources).toEqual(["acme/project"]);
  expect(errors).toEqual([]);
});

test("routes MCP and Local agent to dedicated onboarding and surfaces retry on provider load failure", async ({ page }) => {
  let failProviders = true;
  await page.route("http://127.0.0.1:8100/api/v1/workspaces/work/connections/v31/providers", async route => {
    const headers = {
      "access-control-allow-origin": "http://127.0.0.1:3100",
      "access-control-allow-credentials": "true",
    };
    if (failProviders) {
      await route.fulfill({ status: 500, headers, json: { detail: "Provider metadata unavailable." } });
      return;
    }
    await route.fulfill({ status: 200, headers, json: { providers: directProviders } });
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await expect(page.getByRole("region", { name: "Discover connectors" }).getByText("Provider metadata unavailable.")).toBeVisible();
  failProviders = false;
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByRole("button", { name: "Connect Custom MCP server", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Connect Custom MCP server", exact: true }).click();
  await expect(page.getByLabel("MCP server name")).toBeVisible();

  await page.getByRole("button", { name: "Discover", exact: true }).click();
  await page.getByRole("button", { name: "Connect Local agent", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Local agents" })).toBeVisible();
});
