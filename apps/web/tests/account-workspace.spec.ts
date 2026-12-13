import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";
import { selectWorkspace } from "./workspace-navigation";

const api = "http://127.0.0.1:8100/api/v1";
const headers = { Origin: "http://127.0.0.1:3100" };

test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the isolated FastAPI test backend.");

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
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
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
  await page.getByRole("button", { name: "Connectors", exact: true }).click();
  await page.getByRole("button", { name: "Connected", exact: true }).click();
  await accounts.getByRole("button", { name: "Disconnect", exact: true }).click();
  await expect(accounts.getByText("Revoked", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByRole("button", { name: /^Tools/ }).click();
  await expect(page.getByRole("checkbox", { name: /fixture-engineer.*Project list/ })).toHaveCount(0);
});
