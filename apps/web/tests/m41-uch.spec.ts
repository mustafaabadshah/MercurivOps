import { execFile, spawn, ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { mkdir, mkdtemp, open, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { APIRequestContext, expect, Page, test } from "@playwright/test";
import { openChat, selectWorkspace } from "./workspace-navigation";

const origin = "http://127.0.0.1:3100";
const backendPort = 8100;
const backendOrigin = `http://127.0.0.1:${backendPort}`;
const api = `${backendOrigin}/api/v1`;
const fixture = `${backendOrigin}/__m41_fixture`;
const originHeader = { Origin: origin };
const repoRoot = resolve(process.cwd(), "../..");
const evidenceDir = resolve(repoRoot, "artifacts/m41/uch_browser");
const tracePath = resolve(evidenceDir, "m41_uch_browser_trace.zip");
const evidencePath = resolve(evidenceDir, "browser_journey_evidence.json");
const python = process.env.MERCURIVOPS_TEST_PYTHON || join(
  repoRoot, ".venv-agent", process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
const RAW_LOG_SECRET = "ghp_supersecrettest1234567890";
const FAILED_RUN_ID_TEXT = "9007199254741001";
const JOB_ID_TEXT = "9007199254742001";
const CI_QUESTION =
  "Investigate the failing GitHub Actions CI workflow run and diagnose why the tests are failing. Prepare a minimal verified fix.";
const EXPECTED_MANAGED_TOOLS = new Set([
  "GITHUB_GET_A_REPOSITORY",
  "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
  "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
  "GITHUB_GET_A_COMMIT",
  "GITHUB_GET_REPOSITORY_CONTENT",
  "GITHUB_LIST_PULL_REQUESTS",
]);
const HARNESS_READ_OPS = new Set([
  "get_repo",
  "list_branches",
  "read_file_pinned",
  "list_pulls",
  "inspect_pull",
  "list_workflows",
  "list_runs",
  "list_jobs",
  "read_logs",
]);
const run = promisify(execFile);

test.skip(
  process.env.MERCURIVOPS_M41_BROWSER !== "1",
  "Requires the isolated M41 offline browser fixture orchestration.",
);

type Prep = {
  source_root: string;
  harness_head: string;
  workspace_base: string;
  database_path: string;
  database_url: string;
  encryption_key: string;
  vault_dir: string;
};

type BackendHandle = {
  label: string;
  child: ChildProcess;
  pid: number;
  port: number;
  logPath: string;
  startupSeconds: number;
};

type BackendMeta = {
  role: string;
  worker: string;
  pid: number | null;
  launcher_pid: number | null;
  port: number;
  startup_seconds: number;
  log_file: string;
  stop_seconds?: number;
  exit_code?: number | null;
};

function pause(ms: number) {
  return new Promise<void>(resolvePause => setTimeout(resolvePause, ms));
}

function parseJsonLine<T>(stdout: string, label: string): T {
  const line = stdout.split(/\r?\n/).map(item => item.trim()).filter(item => item.startsWith("{")).at(-1);
  if (!line) throw new Error(`${label} did not print fixture JSON.`);
  return JSON.parse(line) as T;
}

async function prepFixture(): Promise<{ prep: Prep; workdir: string }> {
  const workdir = await mkdtemp(join(tmpdir(), "mercurivops-m41-browser-"));
  const env: Record<string, string | undefined> = { ...process.env, M41_PREP_ROOT: workdir, PYTHONPATH: repoRoot };
  for (const key of Object.keys(env)) {
    if (key.startsWith("MERCURIVOPS_")) delete env[key];
  }
  const { stdout } = await run(python, ["tests/m41_uch_prep.py"], { cwd: repoRoot, env });
  return { prep: parseJsonLine<Prep>(stdout, "M41 fixture prep"), workdir };
}

function backendEnv(prep: Prep, label: string): Record<string, string | undefined> {
  const env: Record<string, string | undefined> = { ...process.env };
  for (const key of Object.keys(env)) {
    if (key.startsWith("MERCURIVOPS_")) delete env[key];
  }
  for (const key of [
    "COMPOSIO_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
    "GOOGLE_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "OMNIROUTE_API_KEY",
    "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY",
  ]) {
    delete env[key];
  }
  return {
    ...env,
    PYTHONPATH: repoRoot,
    M41_DATABASE_URL: prep.database_url,
    M41_PORT: String(backendPort),
    M41_LABEL: label,
    M41_SOURCE_ROOT: prep.source_root,
    M41_HARNESS_HEAD: prep.harness_head,
    M41_WORKSPACE_BASE: prep.workspace_base,
    M41_ENABLE_FIXTURES: "1",
    M41_ENCRYPTION_KEY: prep.encryption_key,
    MERCURIVOPS_ENCRYPTION_KEY: prep.encryption_key,
    MERCURIVOPS_LOCAL_VAULT_DIR: prep.vault_dir,
  };
}

async function waitHealth(child: ChildProcess, logPath: string, timeoutMs = 90_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline && child.exitCode === null) {
    try {
      const response = await fetch(`${backendOrigin}/health`, { signal: AbortSignal.timeout(800) });
      await response.body?.cancel();
      if (response.ok) return;
    } catch {
      // Server not ready yet.
    }
    await pause(200);
  }
  let tail = "";
  try {
    tail = (await readFile(logPath, "utf8")).slice(-1500);
  } catch {
    // Ignore log read errors.
  }
  throw new Error(`M41 fixture backend did not become ready at ${backendOrigin}/health. Log tail: ${tail}`);
}

async function startBackend(prep: Prep, label: string, logName: string, role: string) {
  try {
    const existing = await fetch(`${backendOrigin}/health`, { signal: AbortSignal.timeout(600) });
    await existing.body?.cancel();
    if (existing.ok) throw new Error(`A server is already listening at ${backendOrigin}.`);
  } catch (error) {
    if (String(error).includes("already listening")) throw error;
  }
  const logPath = join(evidenceDir, logName);
  const logHandle = await open(logPath, "w");
  const started = Date.now();
  let child: ChildProcess;
  try {
    child = spawn(python, ["tests/m41_uch_server.py"], {
      cwd: repoRoot,
      env: backendEnv(prep, label),
      stdio: ["ignore", logHandle.fd, logHandle.fd],
      windowsHide: true,
    });
  } finally {
    await logHandle.close();
  }
  if (!child.pid) throw new Error("Failed to spawn M41 fixture backend process.");
  try {
    await waitHealth(child, logPath);
  } catch (error) {
    child.kill();
    throw error;
  }
  const handle: BackendHandle = {
    label, child, pid: child.pid, port: backendPort, logPath,
    startupSeconds: Number(((Date.now() - started) / 1000).toFixed(3)),
  };
  let serverPid: number | null = null;
  try {
    const stateResponse = await fetch(`${fixture}/state`, { signal: AbortSignal.timeout(1500) });
    if (stateResponse.ok) serverPid = (await stateResponse.json()).pid ?? null;
  } catch {
    // Fixture state will be captured again later.
  }
  return {
    handle,
    meta: {
      role, worker: label, pid: serverPid ?? handle.pid,
      launcher_pid: handle.pid, port: backendPort,
      startup_seconds: handle.startupSeconds, log_file: logName,
    } as BackendMeta,
  };
}

async function stopBackend(handle: BackendHandle, meta: BackendMeta) {
  if (handle.child.exitCode === null) {
    const exitPromise = once(handle.child, "exit");
    const started = Date.now();
    if (process.platform === "win32") {
      await run("taskkill", ["/PID", String(handle.pid), "/T", "/F"]).catch(() => undefined);
    } else {
      handle.child.kill("SIGTERM");
    }
    await Promise.race([exitPromise, pause(15_000)]);
    if (handle.child.exitCode === null) {
      handle.child.kill();
      await Promise.race([once(handle.child, "exit"), pause(5_000)]);
    }
    meta.stop_seconds = Number(((Date.now() - started) / 1000).toFixed(3));
    meta.exit_code = handle.child.exitCode;
  }
  return meta;
}

async function seedManagedProject(
  request: APIRequestContext,
  workspaceId: string,
  projectId: string,
) {
  const response = await request.post(`${fixture}/seed-managed-project`, {
    headers: originHeader,
    data: { workspace_id: workspaceId, project_id: projectId },
  });
  expect(response.status(), await response.text()).toBe(200);
  return response.json();
}

function expectHarnessReadOnly(harnessState: any, label: string, options: { requireReadLogs?: boolean } = {}) {
  const { requireReadLogs = true } = options;
  expect(harnessState.write_request_count, label).toBe(0);
  expect(harnessState.write_ops, label).toEqual([]);
  expect(harnessState.branches, label).toEqual(["main"]);
  expect(harnessState.pull_count, label).toBe(0);
  expect(harnessState.commit_count, label).toBe(1);
  expect(harnessState.revoked, label).toBe(false);
  for (const op of harnessState.read_ops as string[]) {
    expect(HARNESS_READ_OPS.has(op), `${label}: unexpected harness read op ${op}`).toBe(true);
  }
  for (const op of Object.keys(harnessState.op_counts ?? {})) {
    expect(HARNESS_READ_OPS.has(op), `${label}: unexpected harness op ${op}`).toBe(true);
  }
  if (requireReadLogs) expect(harnessState.read_ops, label).toContain("read_logs");
}

function scoreAnswer(answer: string, head: string, repoFullName: string) {
  const checks: Array<{ name: string; passed: boolean; detail: string }> = [
    { name: "local_mode_labeled", passed: answer.includes("Local evidence mode (deterministic; no external LLM key configured)."), detail: "local deterministic mode clearly labeled" },
    { name: "repository_identified", passed: answer.includes(repoFullName), detail: "repository identity grounded" },
    { name: "commit_identified", passed: answer.includes(head.slice(0, 12)), detail: "pinned commit grounded" },
    { name: "failing_run_identified", passed: answer.includes(FAILED_RUN_ID_TEXT), detail: "failing workflow run id grounded" },
    { name: "failing_job_identified", passed: answer.includes(JOB_ID_TEXT), detail: "failing job id grounded" },
    { name: "failing_step_identified", passed: answer.includes("Run pytest"), detail: "failing step identified" },
    { name: "root_cause_grounded", passed: /Diagnosis \(evidence-grounded\):/.test(answer) && /multiply/i.test(answer), detail: "root cause tied to evidence" },
    { name: "correction_marked_unexecuted", passed: answer.includes("Proposed correction (not executed):") && answer.includes("Isolated validation: validated"), detail: "proposed correction unexecuted and validated" },
    { name: "decision_only_plan", passed: answer.includes("decision-only review; execution_permitted=false.") && answer.includes("Next action: review the decision-only plan in chat."), detail: "immutable decision-only plan surfaced" },
    { name: "read_only_boundary", passed: answer.includes("No branch, pull request, or repository write was attempted"), detail: "write execution disabled boundary stated" },
    { name: "evidence_provenance", passed: answer.includes("Evidence provenance:") && answer.includes("m50_github_engine") && answer.includes("composio_managed_github_read_only"), detail: "managed read + M50 log provenance stated" },
    { name: "secret_redacted", passed: !answer.includes(RAW_LOG_SECRET) && answer.includes("[REDACTED]"), detail: "raw log secret redacted" },
  ];
  return {
    total: checks.length,
    passed: checks.filter(item => item.passed).length,
    checks,
  };
}

test("validates the M41 unified chat execution harness journey in the browser on an offline fixture backend", async (
  { page, context },
) => {
  test.setTimeout(600_000);
  await mkdir(evidenceDir, { recursive: true });
  await context.tracing.start({ screenshots: true, snapshots: true, sources: false });
  const { prep, workdir } = await prepFixture();
  let backend = await startBackend(prep, "m41-1", "backend-1.log", "initial");
  const journey: Record<string, any> = {
    contract_version: "m41.chat.v1",
    fixture_only: true,
    live_provider_calls: false,
    live_model: "NOT RUN",
    database_backend: "sqlite",
    started_at: new Date().toISOString(),
    workdir,
    prep: {
      source_root: prep.source_root,
      harness_head: prep.harness_head,
      workspace_base: prep.workspace_base,
      database_path: prep.database_path,
    },
    backend_processes: [backend.meta],
    steps: [] as string[],
    live_limitations: [
      "Live LLM provider calls were not executed (no external provider keys were configured).",
      "Live Composio/GitHub provider connectivity was not executed; the managed transport and OAuth completion are deterministic local fixtures.",
      "GitHub writes remain disabled (P7_1_WRITE_EXECUTION_DISABLED) and were not attempted.",
      "The browser journey used SQLite development persistence; PostgreSQL migration/restart validation is reported separately.",
    ],
  };
  try {
    // 1. Isolated account, workspace, local model and project via real API routes.
    const email = "m41-browser@example.test";
    const password = "disposable-browser-account-password";
    const registered = await page.request.post(`${api}/auth/register`, {
      headers: originHeader, data: { email, password },
    });
    expect(registered.status(), await registered.text()).toBe(201);
    const workspaceResponse = await page.request.post(`${api}/workspaces`, {
      headers: originHeader, data: { name: "M41 Browser Fixture" },
    });
    expect(workspaceResponse.status()).toBe(201);
    const workspaceId = (await workspaceResponse.json()).id;
    const modelResponse = await page.request.put(`${api}/workspaces/${workspaceId}/model`, {
      headers: originHeader, data: { provider: "local" },
    });
    expect(modelResponse.status(), await modelResponse.text()).toBe(200);
    const projectResponse = await page.request.post(`${api}/workspaces/${workspaceId}/projects`, {
      headers: originHeader, data: { name: "M41 Browser Project" },
    });
    expect(projectResponse.status(), await projectResponse.text()).toBe(201);
    const projectId = (await projectResponse.json()).id;
    const seed = await seedManagedProject(page.request, workspaceId, projectId);
    expect(seed.fixture_only).toBe(true);
    expect(seed.connected).toBe(false);
    expect(seed.granted).toBe(false);
    journey.account = { workspace_id: workspaceId, project_id: projectId, owner_id: seed.owner_id, fixture_repository: seed.full_name, fixture_head: seed.head };
    journey.steps.push("registered isolated account, local evidence model, project and managed-project source seeded pending authorization");

    // 2. Open the real production frontend, select project context and send the CI request.
    await page.goto(origin);
    await selectWorkspace(page, workspaceId);
    await openChat(page);
    await page.getByLabel("Project context").click();
    await expect(page.getByLabel("Chat context")).toBeVisible();
    await page.getByLabel("Chat context").selectOption(`project:${projectId}`);
    await page.getByRole("textbox", { name: "Message" }).fill(CI_QUESTION);
    await page.getByRole("button", { name: "Send", exact: true }).click();

    // 3. Structured in-chat authorization interrupt with no live provider redirect.
    const authCard = page.getByRole("region", { name: "In-chat authorization required" });
    await expect(authCard).toBeVisible({ timeout: 45_000 });
    const attemptId = await authCard.getAttribute("data-attempt-id");
    expect(attemptId).toMatch(/^mauth_/);
    await expect(page.getByTestId("chat-managed-repository")).toContainText(seed.full_name);
    const authHref = await authCard.getByRole("link", { name: "Authorize github" }).getAttribute("href");
    expect(authHref).toContain("https://backend.composio.dev/connect/");
    await expect(page.getByTestId("chat-resume-state")).toContainText("Resume state:");
    await expect(page.getByTestId("chat-resume-state")).toContainText(/Resume state: (Authorization status: pending|Waiting for authorization)/, { timeout: 15_000 });
    const conversations = await (await page.request.get(`${api}/workspaces/${workspaceId}/conversations`)).json();
    expect(conversations.length).toBeGreaterThan(0);
    const conversationId = conversations[0].id;
    expect(conversations[0].project_id).toBe(projectId);
    const threadId = createHash("sha256").update(`${workspaceId}:${seed.owner_id}:${conversationId}`).digest("hex");
    const runsBefore = await (await page.request.get(`${api}/workspaces/${workspaceId}/conversations/${conversationId}/runs`)).json();
    expect(runsBefore.length).toBeGreaterThan(0);
    const parentRunId = runsBefore[0].id;
    expect(runsBefore[0].status).toBe("INTERRUPTED");
    journey.interrupt = {
      attempt_id: attemptId,
      conversation_id: conversationId,
      thread_id: threadId,
      parent_run_id: parentRunId,
      authorize_url_origin: "https://backend.composio.dev",
      resume_state_text: await page.getByTestId("chat-resume-state").innerText(),
      auth_card_visible: true,
    };
    await page.screenshot({ path: join(evidenceDir, "01-auth-required.png"), animations: "disabled", fullPage: true });
    journey.steps.push("chat routed through canonical runtime and surfaced in-chat AUTH_REQUIRED interrupt with attempt polling");

    // 4. Fixture simulates external OAuth completion; UI polling moves to repository grant.
    const completeResponse = await page.request.post(
      `${api}/workspaces/${workspaceId}/managed-integrations/attempts/${attemptId}/complete`,
      { headers: originHeader, data: {} },
    );
    expect(completeResponse.status(), await completeResponse.text()).toBe(200);
    const completeBody = await completeResponse.json();
    expect(completeBody.connection_id).toMatch(/^conn_cmp_/);
    expect(completeBody.thread_id).toBe(threadId);
    expect(completeBody.run_id).toBe(parentRunId);
    const grantInput = authCard.getByLabel("Grant repository");
    await expect(grantInput).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId("chat-resume-state")).toContainText("Repository grant required");
    await page.screenshot({ path: join(evidenceDir, "02-grant-required.png"), animations: "disabled", fullPage: true });
    await grantInput.fill(seed.full_name);
    const grantButton = authCard.getByRole("button", { name: "Grant repository" });
    await expect(grantButton).toBeEnabled();
    await grantButton.click();

    // 5. Auto-resume completes the read-only CI investigation with verification + decision-only plan.
    await expect(authCard).toBeHidden({ timeout: 90_000 });
    const workflowCard = page.getByTestId("chat-workflow-result");
    await expect(workflowCard).toBeVisible({ timeout: 90_000 });
    await expect(workflowCard).toHaveAttribute("data-workflow-status", "AWAITING_APPROVAL");
    const workflowId = await workflowCard.getAttribute("data-workflow-id");
    expect(workflowId).toMatch(/^wfp_/);
    await expect(page.getByTestId("chat-workflow-repository")).toContainText(seed.full_name);
    await expect(page.getByTestId("chat-workflow-repository")).toContainText(seed.head.slice(0, 12));
    await expect(page.getByTestId("chat-workflow-provenance")).toContainText("composio_managed_github_read_only");
    await expect(page.getByTestId("chat-workflow-provenance")).toContainText("m50_github_engine");
    await expect(page.getByTestId("chat-workflow-gaps")).toContainText("CAPABILITY_GAP_CI_JOB_LOGS");
    await expect(page.getByTestId("chat-workflow-diagnosis")).toContainText("multiply");
    await expect(page.getByTestId("chat-workflow-correction")).toContainText("unexecuted");
    await expect(page.getByTestId("chat-workflow-plan")).toContainText("decision_only=true");
    await expect(page.getByTestId("chat-workflow-plan")).toContainText("execution_permitted=false");
    await expect(page.getByTestId("chat-workflow-plan")).toContainText("write_execution_enabled=false");
    await expect(page.getByTestId("chat-verification-card")).toHaveAttribute("data-verification-status", "VERIFIED_SUCCESS");
    await expect(page.getByTestId("chat-local-evidence-badge")).toBeVisible();
    await expect(page.getByTestId("chat-local-evidence-badge")).toContainText("Local evidence · deterministic");
    await expect(page.getByTestId("chat-recovery-status")).toContainText("deepagents");
    await expect(page.getByTestId("chat-plan-card")).toBeVisible();
    const resumedText = await page.locator("body").innerText();
    expect(resumedText).not.toContain(RAW_LOG_SECRET);
    expect(resumedText).toContain("Local evidence mode (deterministic; no external LLM key configured).");
    expect(resumedText).toContain("Proposed correction (not executed):");
    expect(resumedText).toContain("No branch, pull request, or repository write was attempted");
    expect(await workflowCard.getByRole("button", { name: /execute|apply patch|create pull request|create branch/i }).count()).toBe(0);
    await page.screenshot({ path: join(evidenceDir, "03-workflow-result.png"), animations: "disabled", fullPage: true });

    const detailResponse = await page.request.get(
      `${api}/workspaces/${workspaceId}/projects/${projectId}/workflows/${workflowId}`,
    );
    expect(detailResponse.status()).toBe(200);
    const detailText = await detailResponse.text();
    expect(detailText).not.toContain(RAW_LOG_SECRET);
    const detail = JSON.parse(detailText);
    expect(detail.contract_version).toBe("p7.3");
    expect(detail.status).toBe("AWAITING_APPROVAL");
    expect(detail.write_execution_enabled).toBe(false);
    expect(detail.write_execution?.reason || detail.write_execution?.code).toBeTruthy();
    const detailPlan = detail.execution_plan ?? {};
    expect(detailPlan.plan_id).toMatch(/^eplan_/);
    expect(detailPlan.revision).toBe(1);
    expect(detailPlan.content_digest).toBeTruthy();
    expect(detail.approval).toBeNull();
    expect(detail.audit.chain_valid).toBe(true);
    expect(detail.audit.workspace_chain_valid).toBe(true);
    journey.resumed_workflow = {
      workflow_id: workflowId,
      status: detail.status,
      plan_id: detailPlan.plan_id,
      plan_revision: detailPlan.revision,
      plan_digest: detailPlan.content_digest,
      proposal_id: detail.proposal_id,
      write_execution_enabled: detail.write_execution_enabled,
      write_execution: detail.write_execution,
      audit_chain_valid: detail.audit.chain_valid,
      workspace_chain_valid: detail.audit.workspace_chain_valid,
      verification_status: await page.getByTestId("chat-verification-status").innerText(),
    };
    journey.steps.push("completed in-chat authorization, explicit repository grant, auto-resume, governed CI investigation and independent verification");

    // 6. Approve the decision-only plan in the UI; execution remains disabled.
    const approveButton = workflowCard.getByRole("button", { name: "Approve decision (no execution)" });
    await expect(approveButton).toBeVisible();
    await approveButton.click();
    await expect(workflowCard.getByRole("status")).toContainText("Human approval recorded", { timeout: 20_000 });
    await expect(workflowCard).toHaveAttribute("data-workflow-status", "APPROVED", { timeout: 20_000 });
    await expect(workflowCard.getByTestId("chat-workflow-approval")).toContainText("APPROVED");
    expect(await workflowCard.getByRole("button", { name: /execute|apply patch|create pull request|create branch/i }).count()).toBe(0);
    await page.screenshot({ path: join(evidenceDir, "04-decision-only-approved.png"), animations: "disabled", fullPage: true });
    const approvedDetailResponse = await page.request.get(
      `${api}/workspaces/${workspaceId}/projects/${projectId}/workflows/${workflowId}`,
    );
    expect(approvedDetailResponse.status()).toBe(200);
    const approvedDetail = await approvedDetailResponse.json();
    expect(approvedDetail.status).toBe("APPROVED");
    expect(approvedDetail.approval.decision).toBe("APPROVED");
    expect(approvedDetail.approval.decision_scope).toBe("proposal_review_only");
    expect(approvedDetail.approval.execution_permitted).toBe(false);
    expect(approvedDetail.approval.write_execution_enabled).toBe(false);
    expect(approvedDetail.write_execution_enabled).toBe(false);
    expect(approvedDetail.audit.chain_valid).toBe(true);
    journey.approval = {
      status: approvedDetail.status,
      decision_scope: approvedDetail.approval.decision_scope,
      approval_digest: approvedDetail.approval.approval_digest,
      execution_permitted: approvedDetail.approval.execution_permitted,
      write_execution_enabled: approvedDetail.write_execution_enabled,
      approval_binds_plan: approvedDetail.approval.approval_binds_plan,
    };
    journey.steps.push("recorded decision-only approval in UI with execution and GitHub writes disabled");

    // 7. Read-only, no-secret and audit evidence from the real backend.
    const stateBefore = await (await page.request.get(`${fixture}/state`)).json();
    expect(stateBefore.fixture_mode).toBe(true);
    expect(stateBefore.live_provider_calls).toBe(false);
    expect(stateBefore.write_execution_enabled).toBe(false);
    expectHarnessReadOnly(stateBefore.harness, "before-restart");
    expect(stateBefore.proposer.call_count).toBe(1);
    expect(stateBefore.proposer.describe.live_calls).toBe(false);
    const sessionSlugs = (stateBefore.managed_transport.session_calls as any[]).map(call => call.slug);
    expect(sessionSlugs.length).toBeGreaterThan(0);
    for (const slug of sessionSlugs) {
      expect(EXPECTED_MANAGED_TOOLS.has(slug), `unexpected managed tool slug ${slug}`).toBe(true);
    }
    expect(stateBefore.managed_transport.link_calls.length).toBe(1);
    expect(stateBefore.managed_transport.link_calls[0].callback_url).toContain(attemptId);
    const auditVerify = await (await page.request.get(`${api}/workspaces/${workspaceId}/audit/verify`)).json();
    expect(auditVerify.valid).toBe(true);
    const dbBefore = await (await page.request.get(`${fixture}/db-summary`)).json();
    expect(dbBefore.workflows.length).toBe(1);
    expect(dbBefore.workflows[0].id).toBe(workflowId);
    expect(dbBefore.workflows[0].status).toBe("APPROVED");
    expect(dbBefore.chat_messages.map((m: any) => m.role)).toEqual(["user", "assistant", "assistant"]);
    expect(dbBefore.workflows[0].idempotency_key).toMatch(/^chat-[0-9a-f]{48}$/);
    expect(dbBefore.audit_actions).toContain("managed.auth.completed");
    expect(dbBefore.audit_actions).toContain("managed.repository.granted");
    expect(dbBefore.audit_actions).toContain("managed.run.resumed");
    expect(dbBefore.audit_chain_head).toBeTruthy();
    journey.read_only_evidence = {
      harness: {
        request_count: stateBefore.harness.request_count,
        read_ops: stateBefore.harness.read_ops,
        write_ops: stateBefore.harness.write_ops,
        write_request_count: stateBefore.harness.write_request_count,
        branch_count: stateBefore.harness.branch_count,
        pull_count: stateBefore.harness.pull_count,
        commit_count: stateBefore.harness.commit_count,
      },
      managed_transport: {
        tools_used: Array.from(new Set(sessionSlugs)).sort(),
        session_call_count: stateBefore.managed_transport.session_call_count,
        link_call_count: stateBefore.managed_transport.link_calls.length,
        allowlist_enforced: sessionSlugs.every((slug: string) => EXPECTED_MANAGED_TOOLS.has(slug)),
      },
      proposer: { call_count: stateBefore.proposer.call_count, live_calls: stateBefore.proposer.describe.live_calls },
      audit_chain_valid: auditVerify.valid,
      workflow_audit_chain_valid: detail.audit.chain_valid,
    };
    journey.steps.push("verified read-only harness operations, six-tool allowlist, redaction and valid audit chain");

    // 8. Browser reload reconstructs the completed conversation from durable state.
    await page.reload();
    const afterReloadCard = page.getByTestId("chat-workflow-result");
    await expect(afterReloadCard).toBeVisible({ timeout: 45_000 });
    await expect(afterReloadCard).toHaveAttribute("data-workflow-status", "APPROVED", { timeout: 20_000 });
    await expect(page.getByTestId("chat-verification-card")).toHaveAttribute("data-verification-status", "VERIFIED_SUCCESS");
    await expect(page.getByTestId("chat-local-evidence-badge")).toBeVisible();
    await expect(page.getByTestId("chat-workflow-diagnosis")).toContainText("multiply");
    const reloadText = await page.locator("body").innerText();
    expect(reloadText).not.toContain(RAW_LOG_SECRET);
    await page.screenshot({ path: join(evidenceDir, "05-after-reload.png"), animations: "disabled", fullPage: true });
    journey.reload = { workflow_card_visible: true, workflow_status: await afterReloadCard.getAttribute("data-workflow-status"), verification_status: await page.getByTestId("chat-verification-status").innerText() };
    journey.steps.push("browser reload reconstructed workflow result and verification from durable state");

    // 9. Backend process restart on the same SQLite database reconstructs the same trace.
    await stopBackend(backend.handle, backend.meta);
    backend = await startBackend(prep, "m41-2", "backend-2.log", "restarted");
    journey.backend_processes.push(backend.meta);
    await page.goto(`${origin}/?conversation=${conversationId}`);
    const afterRestartCard = page.getByTestId("chat-workflow-result");
    await expect(afterRestartCard).toBeVisible({ timeout: 45_000 });
    await expect(afterRestartCard).toHaveAttribute("data-workflow-status", "APPROVED", { timeout: 20_000 });
    await expect(page.getByTestId("chat-verification-card")).toHaveAttribute("data-verification-status", "VERIFIED_SUCCESS");
    await expect(page.getByTestId("chat-local-evidence-badge")).toBeVisible();
    await expect(page.getByTestId("chat-workflow-diagnosis")).toContainText("multiply");
    const restartText = await page.locator("body").innerText();
    expect(restartText).not.toContain(RAW_LOG_SECRET);
    await page.screenshot({ path: join(evidenceDir, "06-after-backend-restart.png"), animations: "disabled", fullPage: true });

    const eventsResponse = await page.request.get(
      `${api}/workspaces/${workspaceId}/conversations/${conversationId}/runs/${parentRunId}/events?after=0`,
    );
    expect(eventsResponse.status()).toBe(200);
    const eventsText = await eventsResponse.text();
    expect(eventsText).not.toContain(RAW_LOG_SECRET);
    const eventsPayload = JSON.parse(eventsText);
    expect(eventsPayload.contract_version).toBe("m41.chat.v1");
    expect(eventsPayload.status).toBe("COMPLETED");
    expect(eventsPayload.verification_status).toBe("VERIFIED_SUCCESS");
    expect(eventsPayload.workflow_results.length).toBe(1);
    expect(eventsPayload.workflow_results[0].workflow_id).toBe(workflowId);
    expect(eventsPayload.drafted_plans.length).toBe(1);
    expect(eventsPayload.answer).toContain("Local evidence mode (deterministic; no external LLM key configured).");
    const eventTypes = (eventsPayload.events as any[]).map(event => event.type);
    for (const required of [
      "run_started", "auth_required", "auth_pending", "interrupt", "run_resumed",
      "connected", "grant_required", "granted", "resumed", "workflow_started",
      "workflow_investigation_result", "plan_created", "plan_approval_required",
      "completed", "verification_started", "verification_completed", "run_completed", "managed_phase",
    ]) {
      expect(eventTypes, `missing runtime event ${required}`).toContain(required);
    }
    expect(eventTypes).not.toContain("workflow_failed");
    const seqs = (eventsPayload.events as any[]).map(event => event.sequence);
    expect(seqs).toEqual(Array.from({ length: seqs.length }, (_, index) => index + 1));
    for (const event of eventsPayload.events as any[]) {
      expect(event.contract_version).toBe("m41.chat.v1");
      expect(event.run_id).toBe(parentRunId);
    }
    const detailAfterRestartResponse = await page.request.get(
      `${api}/workspaces/${workspaceId}/projects/${projectId}/workflows/${workflowId}`,
    );
    expect(detailAfterRestartResponse.status()).toBe(200);
    const detailAfterRestartText = await detailAfterRestartResponse.text();
    expect(detailAfterRestartText).not.toContain(RAW_LOG_SECRET);
    const detailAfterRestart = JSON.parse(detailAfterRestartText);
    expect(detailAfterRestart.status).toBe("APPROVED");
    expect(detailAfterRestart.write_execution_enabled).toBe(false);
    expect(detailAfterRestart.audit.chain_valid).toBe(true);
    const auditAfterRestart = await (await page.request.get(`${api}/workspaces/${workspaceId}/audit/verify`)).json();
    expect(auditAfterRestart.valid).toBe(true);
    const dbAfter = await (await page.request.get(`${fixture}/db-summary`)).json();
    expect(dbAfter.workflows.length).toBe(1);
    expect(dbAfter.workflows[0].status).toBe("APPROVED");
    expect(dbAfter.chat_messages.length).toBe(3);
    expect(dbAfter.agent_runs.length).toBe(2);
    const stateAfter = await (await page.request.get(`${fixture}/state`)).json();
    expect(stateAfter.fixture_mode).toBe(true);
    expect(stateAfter.live_provider_calls).toBe(false);
    expectHarnessReadOnly(stateAfter.harness, "after-restart", { requireReadLogs: false });
    expect(stateAfter.harness.request_count).toBe(0);
    expect(stateAfter.managed_transport.session_call_count).toBe(0);
    expect(stateAfter.proposer.call_count).toBe(0);
    const answerQuality = scoreAnswer(eventsPayload.answer, seed.head, seed.full_name);
    expect(answerQuality.passed).toBe(answerQuality.total);
    journey.restart = {
      startup_seconds: backend.meta.startup_seconds,
      workflow_card_visible: true,
      workflow_status: await afterRestartCard.getAttribute("data-workflow-status"),
      verification_status: await page.getByTestId("chat-verification-status").innerText(),
      parent_run_status: eventsPayload.status,
      event_count: eventsPayload.events.length,
      event_types: Array.from(new Set(eventTypes)),
      sequence_contiguous: true,
      workflow_results: eventsPayload.workflow_results.length,
      drafted_plans: eventsPayload.drafted_plans.length,
      workflow_status_persisted: detailAfterRestart.status,
      workflow_audit_chain_valid: detailAfterRestart.audit.chain_valid,
      workspace_audit_chain_valid: auditAfterRestart.valid,
      chat_messages: dbAfter.chat_messages.length,
      agent_runs: dbAfter.agent_runs.length,
      answer_quality: answerQuality,
      no_raw_secret_in_ui_or_api: true,
    };
    journey.answer_quality = answerQuality;
    journey.steps.push("backend process restart reconstructed persisted run events, workflow approval state, audit validity and answer quality");
    journey.verdicts = {
      fixture_browser_journey: "PASS",
      live_provider_calls: "NOT RUN",
      live_model: "NOT RUN",
      github_writes: "NOT APPLICABLE",
      postgres_migration_restart: "NOT RUN",
    };
    journey.completed_at = new Date().toISOString();
  } finally {
    try {
      await context.tracing.stop({ path: tracePath });
    } catch {
      // Preserve original failure if tracing could not be stopped.
    }
    try {
      await stopBackend(backend.handle, backend.meta);
    } catch {
      // Best-effort cleanup of the fixture backend.
    }
    await writeFile(evidencePath, JSON.stringify(journey, null, 2), "utf8");
  }
});
