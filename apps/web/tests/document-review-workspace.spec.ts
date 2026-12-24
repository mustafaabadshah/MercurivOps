import { expect, test } from "@playwright/test";
import { selectWorkspace } from "./workspace-navigation";

const origin = process.env.MERCURIVOPS_TEST_API_ORIGIN || "http://127.0.0.1:8100";
const headers = { Origin: "http://127.0.0.1:3100" };
test.skip(process.env.MERCURIVOPS_BROWSER_TEST !== "1", "Requires the isolated local backend.");

test("persists and continues a document review through the workspace", async ({ page }) => {
  if (origin !== "http://127.0.0.1:8100") {
    await page.route("http://127.0.0.1:8100/api/v1/**", route =>
      route.continue({ url: route.request().url().replace("http://127.0.0.1:8100", origin) }));
  }
  const registration = await page.request.post(origin + "/api/v1/auth/register", {
    headers, data: { email: "document-journey@example.test", password: "disposable-document-password" },
  });
  expect(registration.status()).toBe(201);
  const user = await (await page.request.get(origin + "/api/v1/me")).json();
  const workspace = await page.request.post(origin + "/api/v1/workspaces", { headers, data: { name: "Document journey" } });
  expect(workspace.status()).toBe(201);
  const workspaceId = (await workspace.json()).id;
  const project = await page.request.post(`${origin}/api/v1/workspaces/${workspaceId}/projects`, {
    headers, data: { name: "Team guide" },
  });
  expect(project.status()).toBe(201);
  const seed = await page.request.post(origin + "/__browser_fixture/document-plan", {
    headers, data: { workspace_id: workspaceId, user_id: user.id, project_id: (await project.json()).id },
  });
  expect(seed.status()).toBe(200);
  const { conversation_id, run_id } = await seed.json();
  await page.goto("/");
  await selectWorkspace(page, workspaceId);
  await page.goto(`/?conversation=${conversation_id}`);
  await page.getByText("Review a document").click();
  await page.getByLabel("Document text").fill("Team guide. FAQ. Owner: team lead.");
  await page.getByLabel("Required phrases, one per line").fill("FAQ\nOwner");
  await page.getByLabel("Minimum words (optional)").fill("5");
  await page.getByRole("button", { name: "Start document review" }).click();
  await expect(page.getByText("1 of 3 checks recorded.")).toBeVisible();
  await page.reload();
  await page.getByText("Review a document").click();
  await expect(page.getByText("1 of 3 checks recorded.")).toBeVisible();
  await page.getByRole("button", { name: "Continue review" }).click();
  await expect(page.getByText("Document review · COMPLETED · PASS")).toBeVisible();
  await expect(page.getByText("3 of 3 checks recorded.")).toBeVisible();
  const saved = await page.request.get(`${origin}/api/v1/workspaces/${workspaceId}/conversations/${conversation_id}/runs/${run_id}/document-review`, {
    params: { plan_id: "guide-plan" },
  });
  expect((await saved.json()).verdict).toBe("PASS");
});
