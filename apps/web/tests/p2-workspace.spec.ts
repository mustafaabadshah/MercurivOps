import { randomBytes } from "node:crypto";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { expect, test } from "@playwright/test";

const fixture = "http://127.0.0.1:8100/__browser_fixture/p2";
const evidence = resolve("../../artifacts/p2/browser");
const headers = { Origin: "http://127.0.0.1:3100" };
test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Controlled local backend required");

for (const cancel of [false, true]) {
  test(`live tool activity ${cancel ? "cancels safely" : "completes and reloads"}`, async ({ page, request }) => {
    await mkdir(evidence, { recursive: true });
    expect((await request.post(fixture + "/reset", { headers })).status()).toBe(200);
    await page.goto("/");
    await page.getByRole("button", { name: "New here? Create an account" }).click();
    await page.getByLabel("Work email").fill(`p2-${cancel}@example.test`);
    await page.getByLabel("Password", { exact: true }).fill(randomBytes(24).toString("base64url"));
    await page.getByRole("button", { name: "Create account", exact: true }).click();
    await page.getByRole("button", { name: "Connect a model to start", exact: true }).click();
    await page.getByLabel("Provider", { exact: true }).selectOption("local");
    await page.getByRole("button", { name: "Save and return", exact: true }).click();
    await page.locator("summary[aria-label='Response options']").click();
    await page.getByRole("combobox", { name: "Mode", exact: true }).selectOption("plan");
    await page.locator("summary[aria-label='Response options']").click();
    await page.getByLabel("Message", { exact: true }).fill("P2 controlled investigation");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    await expect(page.getByRole("button", { name: "Stop run", exact: true })).toBeVisible();
    await page.locator("details.run-details > summary").click();
    await page.getByText("For developers: technical log", { exact: true }).click();
    await page.getByText(/^Activity ·/).click();
    await expect(page.locator(".conversation-evidence li").filter({ hasText: "Started: retrieve repository evidence" })).toBeVisible();
    expect(await (await request.get(fixture + "/state")).json()).toEqual({ started: true, finished: false });
    await page.screenshot({ path: resolve(evidence, cancel ? "before-cancel.png" : "live-activity.png") });
    if (cancel) {
      await page.getByRole("button", { name: "Stop run", exact: true }).click();
      await expect(page.getByRole("button", { name: "Cancellation requested", exact: true })).toBeVisible();
    }
    expect((await request.post(fixture + "/release", { headers })).status()).toBe(200);
    const answer = cancel ? "Cancellation confirmed after in-flight work stopped" : "Controlled answer";
    await expect(page.locator(".chat-message.assistant").filter({ hasText: answer })).toBeVisible();
    await expect(page.getByRole("button", { name: "Stop run", exact: true })).toHaveCount(0);
    await expect(page.getByLabel("Message being sent", { exact: true })).toHaveCount(0);
    await page.reload();
    await expect(page.locator(".chat-message.assistant").filter({ hasText: answer })).toBeVisible();
  });
}
