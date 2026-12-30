import type { Page } from "@playwright/test";

export async function openSummary(page: Page, name: string | null, selector?: string) {
  const summary = page.locator(selector ?? `summary[aria-label^="${name}"]`);
  await summary.waitFor({ state: "visible" });
  if (!(await summary.evaluate(element => element.closest("details")?.open))) await summary.click();
}

export async function selectChatContext(page: Page, value: string) {
  await openSummary(page, "Project context");
  await page.getByLabel("Chat context").selectOption(value);
}

export async function selectWorkspace(page: Page, value: string) {
  await openSummary(page, null, ".workspace-switcher > summary");
  await page.locator(`.workspace-switcher button[value="${value}"]`).click();
}

export function signedInControl(page: Page) {
  return page.locator('summary[aria-label="Account"]').or(page.getByRole("button", { name: "Sign out", exact: true }).filter({ visible: true }));
}

export async function openChat(page: Page) {
  const workspace = page.locator(".workspace-frame");
  if (await workspace.getAttribute("data-view") === "chat") return;
  // The logo goes back to the chat that was open. On a narrow screen it is inside the navigation drawer.
  const home = page.getByRole("link", { name: "MercurivOps home" });
  if (!(await home.isVisible())) await page.getByRole("button", { name: "Show navigation" }).click();
  await home.click();
}
