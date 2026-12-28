import { randomBytes } from "node:crypto";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { test, expect } from "@playwright/test";
import { openChat } from "./workspace-navigation";

const api = "http://127.0.0.1:8100/api/v1";
const headers = { Origin: "http://127.0.0.1:3100" };
const evidence = resolve("../../artifacts/p1/browser");
test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the controlled backend");

test("fresh user configures a model without losing the first objective", async ({ page }) => {
  await mkdir(evidence, { recursive: true });
  let interactions = 0;
  const click = async (name: string) => { await page.getByRole("button", { name, exact: true }).click(); interactions++; };
  await page.goto("/");
  await click("New here? Create an account");
  await page.getByLabel("Work email").fill("p1-fresh@example.test"); interactions++;
  await page.getByLabel("Password", { exact: true }).fill(randomBytes(24).toString("base64url")); interactions++;
  await click("Create account");
  await expect(page.getByRole("button", { name: "New chat", exact: true })).toBeVisible();
  expect(interactions).toBe(4); // P0 required six interactions including workspace naming.
  const workspaces = await (await page.request.get(api + "/workspaces")).json();
  expect(workspaces).toHaveLength(1);
  expect(workspaces[0].name).toBe("Personal workspace");
  const base = api + "/workspaces/" + workspaces[0].id;
  await expect(page.getByRole("button", { name: "Connect a model to start", exact: true })).toBeVisible();
  const question = "Explain how to investigate a failing CI pipeline.";
  let chatRequests = 0;
  page.on("request", request => { if (request.url() === base + "/chat" && request.method() === "POST") chatRequests++; });
  await page.getByLabel("Message", { exact: true }).fill(question); interactions++;
  await click("Send");
  await expect(page.getByRole("dialog", { name: "Set up a model" })).toBeVisible();
  expect(chatRequests).toBe(0);
  await page.getByLabel("Provider", { exact: true }).selectOption("groq"); interactions++;
  await page.getByLabel("Workspace API key", { exact: true }).fill(randomBytes(24).toString("base64url")); interactions++;
  await page.screenshot({ path: resolve(evidence, "model-setup.png") });
  await click("Save and return");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(question);
  await page.getByLabel("Response options", { exact: true }).click();
  await expect(page.getByRole("button", { name: "groq · configured locally", exact: true })).toBeVisible();
  await page.getByLabel("Response options", { exact: true }).click();
  expect(chatRequests).toBe(0); // Saving never triggers a provider request.
  const readiness = await (await page.request.get(base + "/model/readiness")).json();
  expect(readiness.externally_verified).toBe(false);
  await click("Send");
  await expect(page.getByText("Backend-integrated fixture reply.", { exact: true })).toBeVisible();
  expect(chatRequests).toBe(1);
  expect(interactions).toBe(10); // Controlled response; not a live-model activation timing.
  await page.screenshot({ path: resolve(evidence, "controlled-response.png") });
  await page.reload();
  await expect(page.getByText("Backend-integrated fixture reply.", { exact: true })).toBeVisible();
  expect(await (await page.request.get(api + "/workspaces")).json()).toHaveLength(1);
});

test("setup cancellation, advanced navigation and modal keyboard keep the draft", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("p1-draft@example.test");
  await page.getByLabel("Password", { exact: true }).fill(randomBytes(24).toString("base64url"));
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  const draft = "Review my next engineering decision";
  await page.getByLabel("Message", { exact: true }).fill(draft);
  await page.getByRole("button", { name: "Connect a model to start", exact: true }).click();
  await expect(page.getByLabel("Provider", { exact: true })).toBeVisible();
  for (let index = 0; index < 10; index++) {
    await page.keyboard.press("Tab");
    expect(await page.locator(":focus").evaluate(element => Boolean(element.closest("dialog")))).toBe(true);
  }
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(draft);
  await page.getByRole("button", { name: "Connect a model to start", exact: true }).click();
  await page.getByRole("button", { name: "Advanced model settings", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Settings", exact: true })).toBeVisible();
  await openChat(page);
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(draft);
  await page.getByRole("button", { name: "Connect a model to start", exact: true }).click();
  await page.getByLabel("Provider", { exact: true }).selectOption("local");
  await page.getByRole("button", { name: "Save and return", exact: true }).click();
  await expect(page.getByRole("button", { name: "Local evidence · no model reasoning", exact: true })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByLabel("Message", { exact: true })).toBeInViewport();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: resolve(evidence, "narrow-composer.png") });
});

test("model errors and returning project context preserve honest state", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("button", { name: "New here? Create an account" }).click();
  await page.getByLabel("Work email").fill("p1-context@example.test");
  await page.getByLabel("Password", { exact: true }).fill(randomBytes(24).toString("base64url"));
  await page.getByRole("button", { name: "Create account", exact: true }).click();
  await expect(page.getByRole("button", { name: "New chat", exact: true })).toBeVisible();
  const workspace = (await (await page.request.get(api + "/workspaces")).json())[0];
  const base = api + "/workspaces/" + workspace.id;
  expect((await page.request.put(base + "/model", { headers, data: { provider: "local" } })).ok()).toBe(true);
  await page.locator('summary[aria-label="Account"]').click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByLabel("New workspace name", { exact: true }).fill("Named after onboarding");
  await page.getByRole("button", { name: "Rename workspace", exact: true }).click();
  await expect(page.getByText("Workspace renamed.", { exact: true })).toBeVisible();
  expect((await (await page.request.get(api + "/workspaces")).json())[0].name).toBe("Named after onboarding");
  await page.getByRole("button", { name: "Projects", exact: true }).click();
  await page.getByLabel("Project name", { exact: true }).fill("Context without URL");
  await page.getByRole("button", { name: "Create project", exact: true }).click();
  await expect(page.getByText("Project created. Add context when you need it.")).toBeVisible();
  await openChat(page);
  await page.route(base + "/chat", route => route.fulfill({ status: 503,
    headers: { "access-control-allow-origin": "http://127.0.0.1:3100", "access-control-allow-credentials": "true" },
    json: { detail: "Controlled provider unavailable" } }));
  await page.getByLabel("Message", { exact: true }).fill("Keep this objective after failure");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.locator("p[role=alert]")).toContainText("Controlled provider unavailable");
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Keep this objective after failure");
  await page.screenshot({ path: resolve(evidence, "provider-error.png") });
});
