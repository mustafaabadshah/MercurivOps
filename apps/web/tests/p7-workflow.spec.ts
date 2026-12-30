import { execFile, spawn, ChildProcess } from "node:child_process";
import { once } from "node:events";
import { mkdir, open, readFile, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { promisify } from "node:util";
import { APIRequestContext, expect, Page, request as playwrightRequest, test } from "@playwright/test";
import { openChat, selectWorkspace, signedInControl } from "./workspace-navigation";

const origin = "http://127.0.0.1:3100";
const backendPort = 8100;
const backendOrigin = `http://127.0.0.1:${backendPort}`;
const api = `${backendOrigin}/api/v1`;
const fixture = `${backendOrigin}/__p7_2_fixture`;
const originHeader = { Origin: origin };
const repoRoot = resolve(process.cwd(), "../..");
const evidenceDir = resolve(repoRoot, "artifacts/p7/p7_2");
const fixtureDir = resolve(evidenceDir, "browser-fixture");
const tracePath = resolve(evidenceDir, "gate3_trace.zip");
const evidencePath = resolve(evidenceDir, "gate3_browser_evidence.json");
const python = process.env.MERCURIVOPS_TEST_PYTHON || join(
  repoRoot, ".venv-agent", process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
const RAW_LOG_SECRET = "ghp_supersecrettest1234567890";
const DISABLED_WRITE_BANNER =
  "GitHub write execution is disabled in P7.1 — approval records the human decision only; no branch, commit, or pull request is created.";
const READ_ONLY_PROVIDER_OPERATIONS = new Set([
  "get_repo", "list_branches", "read_file_pinned", "list_pulls", "inspect_pull",
  "list_workflows", "list_runs", "list_jobs", "read_logs",
]);
const run = promisify(execFile);

test.skip(!process.env.MERCURIVOPS_TEST_POSTGRES, "Requires isolated PostgreSQL (MERCURIVOPS_TEST_POSTGRES).");

type Prep = {
  db_name: string;
  database_url: string;
  source_root: string;
  workspace_base: string;
  head: string;
  encryption_key: string;
  schema_revisions: string[];
  pg_version: string;
};

type BackendHandle = {
  label: string;
  child: ChildProcess;
  pid: number;
  port: number;
  logPath: string;
  startupSeconds: number;
};

function pause(ms: number) {
  return new Promise<void>(resolvePause => setTimeout(resolvePause, ms));
}

function parsePrepOutput(stdout: string): Prep {
  const line = stdout.split(/\r?\n/).map(item => item.trim()).filter(item => item.startsWith("{")).at(-1);
  if (!line) throw new Error("P7.2 browser prep did not print fixture JSON.");
  return JSON.parse(line) as Prep;
}

function backendEnv(prep: Prep, label: string): Record<string, string | undefined> {
  const env: Record<string, string | undefined> = { ...process.env };
  for (const key of [
    "MERCURIVOPS_TEST_POSTGRES", "MERCURIVOPS_DATABASE", "MERCURIVOPS_PERSISTENCE_MODE",
    "MERCURIVOPS_WEB_ORIGIN", "MERCURIVOPS_AUTH_METHODS", "MERCURIVOPS_ENCRYPTION_KEY",
  ]) {
    delete env[key];
  }
  return {
    ...env,
    PYTHONPATH: repoRoot,
    P72_DATABASE_URL: prep.database_url,
    P72_PORT: String(backendPort),
    P72_WORKER_NAME: label,
    P72_SOURCE_ROOT: prep.source_root,
    P72_HARNESS_HEAD: prep.head,
    P72_WORKSPACE_BASE: prep.workspace_base,
    P72_ENABLE_FIXTURES: "1",
    P72_LEASE_SECONDS: "300",
    P72_PROPOSER_DELAY_SECONDS: "0",
    MERCURIVOPS_ENCRYPTION_KEY: prep.encryption_key,
    MERCURIVOPS_LOCAL_VAULT_DIR: join(prep.workspace_base, "vault"),
    MERCURIVOPS_WEB_ORIGIN: origin,
    MERCURIVOPS_AUTH_METHODS: "local",
    MERCURIVOPS_PERSISTENCE_MODE: "test",
    GITHUB_WEBHOOK_SECRET: "p72-browser-webhook",
  };
}

async function waitHealth(child: ChildProcess, logPath: string, timeoutMs = 60_000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline && child.exitCode === null) {
    try {
      const response = await fetch(`${backendOrigin}/health`, { signal: AbortSignal.timeout(800) });
      await response.body?.cancel();
      if (response.ok) return;
    } catch {
      // Server not ready yet.
    }
    await pause(250);
  }
  let tail = "";
  try {
    tail = (await readFile(logPath, "utf8")).slice(-1500);
  } catch {
    // Ignore log read errors.
  }
  throw new Error(`P7.2 backend did not become ready at ${backendOrigin}/health. Log tail: ${tail}`);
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
    child = spawn(python, ["tests/p7_2_server.py"], {
      cwd: repoRoot,
      env: backendEnv(prep, label),
      stdio: ["ignore", logHandle.fd, logHandle.fd],
      windowsHide: true,
    });
  } finally {
    await logHandle.close();
  }
  if (!child.pid) throw new Error("Failed to spawn P7.2 backend process.");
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
    // The fixture state will be captured again at the end of the journey.
  }
  return { handle, meta: { role, worker: label, pid: serverPid ?? handle.pid,
    launcher_pid: handle.pid, server_pid: serverPid, port: backendPort,
    startup_seconds: handle.startupSeconds, log_file: logName } };
}

async function stopBackend(handle: BackendHandle, meta: Record<string, unknown>) {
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
    meta.signal = handle.child.signalCode;
  }
  return meta;
}

async function openProjectEngineering(page: Page, workspaceId: string, projectId: string) {
  await selectWorkspace(page, workspaceId);
  await openChat(page);
  await page.getByRole("navigation", { name: "Workspace" })
    .getByRole("link", { name: "Projects", exact: true }).click();
  await page.getByText("Advanced engineering", { exact: true }).click();
  const projectSelect = page.getByLabel("Project for engineering");
  await expect(projectSelect.locator(`option[value="${projectId}"]`)).toHaveCount(1, { timeout: 20_000 });
  await projectSelect.selectOption(projectId);
}

async function fetchWorkflowList(request: APIRequestContext, wfBaseUrl: string, timeout = 120_000) {
  const response = await request.get(wfBaseUrl, { timeout });
  expect(response.status()).toBe(200);
  return response.json();
}

async function fetchWorkflowDetail(
  request: APIRequestContext, wfBaseUrl: string, workflowId: string, timeout = 120_000,
) {
  const response = await request.get(`${wfBaseUrl}/${workflowId}`, { timeout });
  expect(response.status()).toBe(200);
  return response.json();
}

test("validates the authenticated P7.1 engineering workflow in the browser against PostgreSQL", async (
  { page, browser, context },
) => {
  test.setTimeout(420_000);
  await mkdir(evidenceDir, { recursive: true });
  const evidence: Record<string, any> = {
    gate: "Gate 3 - authenticated Playwright browser journey (PostgreSQL + offline providers)",
    screenshots: [],
    backends: [],
    negative_controls: {},
    browser_errors: [],
    live_provider_calls: false,
  };
  let prep: Prep | null = null;
  let backendHandle: BackendHandle | null = null;
  let backendMeta: Record<string, any> | null = null;
  let passed = false;
  const screenshots: string[] = [];
  const capture = async (browserPage: Page, name: string) => {
    const file = `${name}.png`;
    await browserPage.evaluate(() => window.scrollTo(0, 0)).catch(() => undefined);
    await browserPage.screenshot({ path: join(evidenceDir, file), animations: "disabled", fullPage: true });
    screenshots.push(file);
  };
  const mainErrors: string[] = [];
  const mainResponses: Array<{ status: number; method: string; url: string }> = [];
  page.on("pageerror", error => mainErrors.push(`pageerror: ${error.message}`));
  page.on("console", entry => {
    if (entry.type() === "error") {
      const location = entry.location();
      mainErrors.push(location?.url ? `console: ${entry.text()} [${location.url}]` : `console: ${entry.text()}`);
    }
  });
  page.on("response", response => {
    if (response.status() >= 400) {
      mainResponses.push({ status: response.status(), method: response.request().method(), url: response.url() });
    }
  });

  try {
    await context.tracing.start({ screenshots: true, snapshots: true, sources: false });
    await page.setViewportSize({ width: 1440, height: 900 });

    const prepared = await run(python, ["tests/p7_2_browser_prep.py", "prepare", fixtureDir], {
      cwd: repoRoot,
      env: { ...process.env, PYTHONPATH: repoRoot },
      timeout: 180_000,
      maxBuffer: 8 * 1024 * 1024,
    });
    prep = parsePrepOutput(prepared.stdout);
    evidence.postgres = {
      database_name: prep.db_name,
      pg_version: prep.pg_version,
      schema_revisions: prep.schema_revisions,
      isolated_prefix: "mvo_p72_browser_",
    };
    evidence.fixture_repo = { head: prep.head, mode: "local git fixture + offline StatefulGitHubHarness" };

    const firstStart = await startBackend(prep, "gate3-worker-1", "gate3-backend-1.log", "before_restart");
    backendHandle = firstStart.handle;
    backendMeta = firstStart.meta;
    evidence.backends.push(backendMeta);

    // Authenticate the owner through the real UI.
    await page.goto("/");
    await page.getByRole("button", { name: "New here? Create an account" }).click();
    const ownerEmail = `p72-browser-owner-${Date.now()}@example.test`;
    await page.getByLabel("Work email").fill(ownerEmail);
    await page.getByLabel("Password").fill("P72-browser-disposable-password!");
    await page.getByRole("button", { name: "Create account", exact: true }).click();
    await expect(signedInControl(page)).toBeVisible({ timeout: 20_000 });
    const meResponse = await page.request.get(`${api}/me`);
    expect(meResponse.status()).toBe(200);
    const owner = await meResponse.json();

    const workspaceResponse = await page.request.post(`${api}/workspaces`, {
      headers: originHeader, data: { name: "P7.2 Browser Validation Workspace" },
    });
    expect(workspaceResponse.status()).toBe(201);
    const workspace = await workspaceResponse.json();
    const workspaceId = workspace.id as string;
    const projectResponse = await page.request.post(`${api}/workspaces/${workspaceId}/projects`, {
      headers: originHeader, data: { name: "P7.2 Browser Calculator Project" },
    });
    expect(projectResponse.status()).toBe(201);
    const project = await projectResponse.json();
    const projectId = project.id as string;
    const wfBaseUrl = `${api}/workspaces/${workspaceId}/projects/${projectId}/workflows`;
    const bindResponse = await page.request.post(`${fixture}/bind-repo`, {
      headers: originHeader,
      data: { workspace_id: workspaceId, project_id: projectId },
    });
    expect(bindResponse.status()).toBe(200);
    const binding = await bindResponse.json();
    evidence.repository_binding = {
      full_name: binding.full_name,
      github_repository_id: binding.github_repository_id,
      installation_id: binding.installation_id,
      head_commit: binding.head_commit,
    };

    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(signedInControl(page)).toBeVisible({ timeout: 20_000 });
    await openProjectEngineering(page, workspaceId, projectId);
    const workflow = page.getByRole("region", { name: "P7.1 engineering workflow" });
    await expect(workflow).toBeVisible({ timeout: 20_000 });

    const banner = workflow.getByTestId("workflow-write-disabled-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(DISABLED_WRITE_BANNER);
    await expect(workflow.getByTestId("workflow-runs-unavailable")).toContainText(
      "unavailable in the current evidence mode (MANAGED_EVIDENCE_MODE_REQUIRED)");
    const gapPanel = workflow.getByTestId("workflow-capability-gap");
    await expect(gapPanel).toBeVisible();
    await expect(gapPanel).toContainText("Capability gap: CAPABILITY_GAP_CI_JOB_LOGS");
    await expect(gapPanel).toContainText(
      "CI job logs are not available through Composio's managed read-only tools; no direct API fallback is used.",
    );
    await expect(gapPanel).toContainText(
      "fallback_allowed: false · bypass_allowed: false · managed read-only allowlist unchanged",
    );
    await expect(workflow.getByRole("button", { name: /execute/i })).toHaveCount(0);
    await expect(workflow.getByRole("button", { name: "Start workflow", exact: true })).toBeVisible();
    await capture(page, "01-initial");
    evidence.browser_ui = {
      write_disabled_banner_visible: true,
      capability_gap_visible: true,
      capability_gap_code: "CAPABILITY_GAP_CI_JOB_LOGS",
      no_execute_control: true,
    };

    // Start the first workflow from the UI (cross-origin fetch with Idempotency-Key).
    await workflow.getByLabel("Workflow objective").fill(
      "Investigate the failing CI test and prepare a minimal verified fix (browser journey)",
    );
    await workflow.getByLabel("Optional CI run ID").fill("7001");
    await workflow.getByRole("button", { name: "Start workflow", exact: true }).click();
    await expect(workflow.getByText("AWAITING_APPROVAL", { exact: true }).first()).toBeVisible({ timeout: 90_000 });

    const listAfterFirst = await fetchWorkflowList(page.request, wfBaseUrl);
    expect(listAfterFirst.workflows).toHaveLength(1);
    const firstId = listAfterFirst.workflows[0].workflow_id as string;
    const firstBefore = await fetchWorkflowDetail(page.request, wfBaseUrl, firstId);
    expect(firstBefore.status).toBe("AWAITING_APPROVAL");
    expect(firstBefore.write_execution).toEqual({
      enabled: false, reason: "P7_1_WRITE_EXECUTION_DISABLED",
    });
    expect(firstBefore.write_execution_enabled).toBe(false);

    const evidenceRegion = workflow.getByRole("region", { name: "Workflow evidence" });
    await expect(evidenceRegion).toContainText("Evidence source: m50_github_engine");
    await expect(evidenceRegion).toContainText("managed capability used: false");
    await expect(evidenceRegion).toContainText("managed execute called: false");
    await expect(evidenceRegion).toContainText("Failing run: #7001");
    await expect(evidenceRegion).toContainText("Redacted CI log excerpt");
    const logExcerpt = workflow.getByTestId("workflow-log-excerpt");
    await expect(logExcerpt).toBeVisible();
    await expect(logExcerpt).toContainText("[REDACTED]");
    await expect(logExcerpt).not.toContainText(RAW_LOG_SECRET);

    const proposedRegion = workflow.getByRole("region", { name: "Proposed changes" });
    await expect(proposedRegion).toContainText("No execute control is provided.");
    const diff = workflow.getByTestId("workflow-unified-diff");
    await expect(diff).toBeVisible();
    await expect(diff).toContainText("-    return a + b");
    await expect(diff).toContainText("+    return a * b");

    const verificationRegion = workflow.getByRole("region", { name: "Test and verification results" });
    await expect(verificationRegion).toContainText("Baseline:");
    await expect(verificationRegion).toContainText("Validation:");
    await expect(verificationRegion).toContainText(
      "Independent verification: PASS (verified: true, original preserved: true)",
    );
    await expect(verificationRegion).toContainText("Workspace mode: git_worktree");

    await expect(banner).toBeVisible();
    const auditRegion = workflow.getByRole("region", { name: "Workflow audit history" });
    await expect(auditRegion).toContainText("Workflow chain: valid · Workspace audit chain: valid");
    await expect(auditRegion.locator("ol > li")).toHaveCount(firstBefore.audit_history.length);
    expect(await page.content()).not.toContain(RAW_LOG_SECRET);
    expect(JSON.stringify(firstBefore)).not.toContain(RAW_LOG_SECRET);
    await capture(page, "02-evidence-ready");

    evidence.workflows = {
      first: {
        workflow_id: firstId,
        status_before_restart: firstBefore.status,
        proposal_digest: firstBefore.proposal_digest,
        approval_digest: firstBefore.approval_digest,
        audit_count_before_restart: firstBefore.audit_history.length,
        evidence_source: firstBefore.evidence.source,
        provenance: firstBefore.evidence.provenance,
        failing_run_id: firstBefore.evidence.failing_run.id,
        log_redaction_applied: firstBefore.evidence.log_redacted_count,
        unified_diff_expected: true,
        verification: {
          verdict: firstBefore.test_verification.verification.verdict,
          verified: firstBefore.test_verification.verification.verified,
          original_preserved: firstBefore.test_verification.verification.original_preserved,
          workspace_mode: firstBefore.test_verification.workspace_mode,
        },
        capability_gap: firstBefore.capability_gaps.find((gap: any) => gap.code === "CAPABILITY_GAP_CI_JOB_LOGS"),
        audit_chain_valid: firstBefore.audit.chain_valid,
        workspace_chain_valid: firstBefore.audit.workspace_chain_valid,
      },
    };

    // Restart the backend process while keeping the browser session/cookies.
    const stateBeforeRestart = await (await page.request.get(`${fixture}/state`)).json();
    evidence.harness_before_restart = {
      pid: stateBeforeRestart.pid,
      request_count: stateBeforeRestart.harness.request_count,
      op_counts: stateBeforeRestart.harness.op_counts,
      read_ops: stateBeforeRestart.harness.read_ops,
      write_ops: stateBeforeRestart.harness.write_ops,
      write_request_count: stateBeforeRestart.harness.write_request_count,
      branches: stateBeforeRestart.harness.branches,
      pull_count: stateBeforeRestart.harness.pull_count,
      commit_count: stateBeforeRestart.harness.commit_count,
      proposer_call_count: stateBeforeRestart.proposer.call_count,
    };
    await stopBackend(backendHandle, backendMeta!);
    backendHandle = null;
    backendMeta = null;
    let backendStopped = false;
    try {
      await page.request.get(`${api}/me`, { timeout: 2_000 });
    } catch {
      backendStopped = true;
    }
    expect(backendStopped).toBe(true);

    const restartStarted = Date.now();
    const secondStart = await startBackend(prep, "gate3-worker-2", "gate3-backend-2.log", "after_restart");
    backendHandle = secondStart.handle;
    backendMeta = secondStart.meta;
    evidence.backends.push(backendMeta);
    evidence.restart = {
      stopped_then_started: true,
      wall_seconds_including_startup: Number(((Date.now() - restartStarted) / 1000).toFixed(3)),
    };

    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(signedInControl(page)).toBeVisible({ timeout: 20_000 });
    const meAfterRestart = await page.request.get(`${api}/me`);
    expect(meAfterRestart.status()).toBe(200);
    expect((await meAfterRestart.json()).id).toBe(owner.id);
    const firstAfter = await fetchWorkflowDetail(page.request, wfBaseUrl, firstId);
    expect(firstAfter.status).toBe("AWAITING_APPROVAL");
    expect(firstAfter.proposal_digest).toBe(firstBefore.proposal_digest);
    expect(firstAfter.audit_history.length).toBe(firstBefore.audit_history.length);
    expect(firstAfter.evidence.log_excerpt).toBe(firstBefore.evidence.log_excerpt);
    expect(firstAfter.proposed_changes.unified_diff).toBe(firstBefore.proposed_changes.unified_diff);
    expect(firstAfter.audit.chain_valid).toBe(true);
    expect(firstAfter.audit.workspace_chain_valid).toBe(true);

    await openProjectEngineering(page, workspaceId, projectId);
    await expect(workflow).toBeVisible({ timeout: 20_000 });
    await expect(workflow.getByRole("listitem").filter({ hasText: firstId })).toBeVisible({ timeout: 20_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(firstId);
    await expect(workflow.getByText("AWAITING_APPROVAL", { exact: true }).first()).toBeVisible();
    await expect(workflow.getByTestId("workflow-unified-diff")).toContainText("+    return a * b");
    await expect(workflow.getByTestId("workflow-log-excerpt")).toContainText("[REDACTED]");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    await capture(page, "03-after-restart");
    evidence.restart.browser_session_retained = true;
    evidence.restart.workflow_persisted = true;
    evidence.workflows.first.status_after_restart = firstAfter.status;
    evidence.workflows.first.audit_count_after_restart = firstAfter.audit_history.length;

    // Controlled proposer failure, then owner resume from the UI.
    const failConfig = await page.request.post(`${fixture}/config`, {
      headers: originHeader, data: { fail_next: true },
    });
    expect(failConfig.status()).toBe(200);
    expect((await failConfig.json()).control.fail_next).toBe(true);
    await workflow.getByLabel("Workflow objective").fill(
      "Investigate failing CI run and recover after controlled proposer failure",
    );
    await workflow.getByLabel("Optional CI run ID").fill("7001");
    await workflow.getByRole("button", { name: "Start workflow", exact: true }).click();
    const errorAlert = workflow.locator("p[role='alert']");
    await expect(errorAlert).toBeVisible({ timeout: 30_000 });
    const errorText = await errorAlert.innerText();
    expect(errorText).toContain("Controlled P7.2 offline proposer failure");
    expect(errorText).toContain("code=WORKFLOW_MODEL_PROPOSAL_FAILED");
    expect(errorText).toContain("stage=model_proposal");
    const idMatch = errorText.match(/workflow=([^\s]+)/);
    expect(idMatch).not.toBeNull();
    const failedId = idMatch![1];

    await workflow.getByRole("button", { name: "Refresh workflows", exact: true }).click();
    await expect(workflow.getByRole("listitem").filter({ hasText: failedId })).toBeVisible({ timeout: 20_000 });
    await workflow.getByRole("listitem").filter({ hasText: failedId }).click();
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(failedId);
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("FAILED", { exact: true })).toBeVisible();
    await expect(workflow.getByText("Failure at model_proposal: WORKFLOW_MODEL_PROPOSAL_FAILED", { exact: false }))
      .toBeVisible();
    const resumeButton = workflow.getByRole("button", { name: "Resume workflow (owner)", exact: true });
    await expect(resumeButton).toBeVisible();
    await capture(page, "04-failed");

    await resumeButton.click();
    await expect(workflow.getByText("Workflow resumed as AWAITING_APPROVAL (attempt 2).", { exact: false }))
      .toBeVisible({ timeout: 90_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible();
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText("attempt 2");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" })).toContainText("workflow_resume_claimed");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    const resumedDetail = await fetchWorkflowDetail(page.request, wfBaseUrl, failedId);
    expect(resumedDetail.status).toBe("AWAITING_APPROVAL");
    expect(resumedDetail.attempt).toBe(2);
    expect(resumedDetail.audit.chain_valid).toBe(true);
    expect(resumedDetail.audit.workspace_chain_valid).toBe(true);
    expect(resumedDetail.audit_history.filter((event: any) => event.stage === "workflow_resume_claimed")).toHaveLength(1);
    await capture(page, "05-resumed");
    evidence.workflows.resumed = {
      workflow_id: failedId,
      initial_failure_status_code: 409,
      initial_failure_code: "WORKFLOW_MODEL_PROPOSAL_FAILED",
      initial_failure_stage: "model_proposal",
      final_status: resumedDetail.status,
      attempt: resumedDetail.attempt,
      workflow_resume_claimed_events: 1,
      proposal_digest: resumedDetail.proposal_digest,
      chain_valid: resumedDetail.audit.chain_valid,
      workspace_chain_valid: resumedDetail.audit.workspace_chain_valid,
    };

    // Approve the first workflow from the UI (decision-only).
    await workflow.getByRole("listitem").filter({ hasText: firstId }).click();
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(firstId);
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible({ timeout: 20_000 });
    await workflow.getByLabel("Approval or rejection reason").fill(
      "Approved in P7.2 browser validation (decision only; no execution)",
    );
    await workflow.getByRole("button", { name: "Approve decision (no execution)", exact: true }).click();
    await expect(workflow.getByText(
      "Human approval recorded. Write execution remains disabled; no GitHub branch, commit, or pull request was created.",
      { exact: false },
    )).toBeVisible({ timeout: 30_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("APPROVED", { exact: true })).toBeVisible();
    const approvalRegion = workflow.getByRole("region", { name: "Human approval decision" });
    await expect(approvalRegion).toContainText("Decision: APPROVED");
    await expect(approvalRegion).toContainText("write_execution_enabled: false");
    await expect(workflow.getByRole("button", { name: "Approve decision (no execution)", exact: true })).toHaveCount(0);
    await expect(workflow.getByRole("button", { name: "Reject proposal", exact: true })).toHaveCount(0);
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("human_approval_recorded");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    const firstApproved = await fetchWorkflowDetail(page.request, wfBaseUrl, firstId);
    expect(firstApproved.status).toBe("APPROVED");
    expect(firstApproved.approval.decision).toBe("APPROVED");
    expect(firstApproved.approval.write_execution_enabled).toBe(false);
    expect(firstApproved.approval_digest).toBeTruthy();
    expect(firstApproved.write_execution.enabled).toBe(false);
    expect(firstApproved.audit.chain_valid).toBe(true);
    expect(firstApproved.audit.workspace_chain_valid).toBe(true);
    expect(firstApproved.audit_history.at(-1).stage).toBe("human_approval_recorded");
    expect(firstApproved.audit_history.filter((event: any) => event.stage === "human_approval_recorded"))
      .toHaveLength(1);
    await capture(page, "06-approved");
    evidence.workflows.first.status = firstApproved.status;
    evidence.workflows.first.approval_digest = firstApproved.approval_digest;
    evidence.workflows.first.approval_decision = firstApproved.approval.decision;
    evidence.workflows.first.approval_write_execution_enabled = firstApproved.approval.write_execution_enabled;
    evidence.workflows.first.audit_history_final = firstApproved.audit_history.length;
    evidence.workflows.first.chain_valid_final = firstApproved.audit.chain_valid;

    // Reject the resumed workflow from the UI.
    await workflow.getByRole("listitem").filter({ hasText: failedId }).click();
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(failedId);
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible({ timeout: 20_000 });
    await workflow.getByLabel("Approval or rejection reason").fill(
      "Rejected in P7.2 browser validation (decision only)",
    );
    await workflow.getByRole("button", { name: "Reject proposal", exact: true }).click();
    await expect(workflow.getByText("Rejection recorded. Write execution remains disabled.", { exact: false }))
      .toBeVisible({ timeout: 30_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("REJECTED", { exact: true })).toBeVisible();
    await expect(workflow.getByRole("region", { name: "Human approval decision" }))
      .toContainText("Decision: REJECTED");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("human_rejection_recorded");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    const resumedRejected = await fetchWorkflowDetail(page.request, wfBaseUrl, failedId);
    expect(resumedRejected.status).toBe("REJECTED");
    expect(resumedRejected.approval.decision).toBe("REJECTED");
    expect(resumedRejected.approval_digest).toBeNull();
    expect(resumedRejected.audit.chain_valid).toBe(true);
    expect(resumedRejected.audit.workspace_chain_valid).toBe(true);
    expect(resumedRejected.audit_history.at(-1).stage).toBe("human_rejection_recorded");
    await capture(page, "07-rejected");
    await capture(page, "08-audit");
    evidence.workflows.resumed.status = resumedRejected.status;
    evidence.workflows.resumed.approval_decision = resumedRejected.approval.decision;
    evidence.workflows.resumed.approval_digest = resumedRejected.approval_digest;
    evidence.workflows.resumed.audit_history_final = resumedRejected.audit_history.length;
    evidence.workflows.resumed.chain_valid_final = resumedRejected.audit.chain_valid;

    // Create a third pending workflow for member/cross-tenant authorization checks.
    const pendingResponse = await page.request.post(wfBaseUrl, {
      headers: { ...originHeader, "Idempotency-Key": "p72-browser-pending-1" },
      data: { objective: "Pending decision for authorization check", run_id: 7001 },
      timeout: 120_000,
    });
    expect(pendingResponse.status()).toBe(201);
    const pendingDetail = await pendingResponse.json();
    const pendingId = pendingDetail.workflow_id as string;
    expect(pendingDetail.status).toBe("AWAITING_APPROVAL");
    evidence.workflows.pending = {
      workflow_id: pendingId,
      status: pendingDetail.status,
      proposal_digest: pendingDetail.proposal_digest,
      audit_history_count: pendingDetail.audit_history.length,
    };

    // Member (non-owner) can read but cannot approve/reject/resume in UI or API.
    const memberApi = await playwrightRequest.newContext({ baseURL: backendOrigin });
    try {
      const memberRegister = await memberApi.post(`${api}/auth/register`, {
        headers: originHeader,
        data: { email: `p72-browser-member-${Date.now()}@example.test`, password: "P72-browser-member-password!" },
      });
      expect(memberRegister.status()).toBe(201);
      const memberMe = await memberApi.get(`${api}/me`);
      expect(memberMe.status()).toBe(200);
      const memberId = (await memberMe.json()).id as string;
      const addMember = await page.request.post(`${fixture}/add-member`, {
        headers: originHeader,
        data: { workspace_id: workspaceId, user_id: memberId, role: "member" },
      });
      expect(addMember.status()).toBe(200);
      const memberList = await memberApi.get(wfBaseUrl);
      expect(memberList.status()).toBe(200);
      expect((await memberList.json()).workflows).toHaveLength(3);
      const memberApprove = await memberApi.post(`${wfBaseUrl}/${pendingId}/approve`, {
        headers: originHeader, data: { reason: "Member approval should be denied" },
      });
      const memberReject = await memberApi.post(`${wfBaseUrl}/${pendingId}/reject`, {
        headers: originHeader, data: { reason: "Member rejection should be denied" },
      });
      const memberResume = await memberApi.post(`${wfBaseUrl}/${pendingId}/resume`, { headers: originHeader });
      for (const response of [memberApprove, memberReject, memberResume]) {
        expect([403, 404]).toContain(response.status());
      }

      const memberStorage = await memberApi.storageState();
      const memberContext = await browser.newContext({
        baseURL: origin, storageState: memberStorage, viewport: { width: 1440, height: 900 },
      });
      const memberErrors: string[] = [];
      try {
        const memberPage = await memberContext.newPage();
        memberPage.on("pageerror", error => memberErrors.push(`pageerror: ${error.message}`));
        memberPage.on("console", entry => { if (entry.type() === "error") memberErrors.push(`console: ${entry.text()}`); });
        await memberPage.goto("/", { waitUntil: "domcontentloaded" });
        await expect(signedInControl(memberPage)).toBeVisible({ timeout: 20_000 });
        await openProjectEngineering(memberPage, workspaceId, projectId);
        const memberWorkflow = memberPage.getByRole("region", { name: "P7.1 engineering workflow" });
        await expect(memberWorkflow).toBeVisible({ timeout: 20_000 });
        await expect(memberWorkflow.getByRole("listitem").filter({ hasText: pendingId })).toBeVisible({ timeout: 20_000 });
        await memberWorkflow.getByRole("listitem").filter({ hasText: pendingId }).click();
        await expect(memberWorkflow.getByRole("region", { name: "Workflow status" })).toContainText(pendingId);
        await expect(memberWorkflow.getByRole("region", { name: "Workflow status" })
          .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible();
        await expect(memberWorkflow.getByText(
          "Workspace owner approval is required to record a decision.", { exact: false },
        )).toBeVisible();
        await expect(memberWorkflow.getByRole("button", { name: "Approve decision (no execution)", exact: true }))
          .toHaveCount(0);
        await expect(memberWorkflow.getByRole("button", { name: "Reject proposal", exact: true }))
          .toHaveCount(0);
        await expect(memberWorkflow.getByRole("button", { name: "Resume workflow (owner)", exact: true }))
          .toHaveCount(0);
        await expect(memberWorkflow.getByRole("region", { name: "Workflow evidence" }))
          .toContainText("Evidence source: m50_github_engine");
        expect(await memberPage.content()).not.toContain(RAW_LOG_SECRET);
        await capture(memberPage, "09-member-readonly");
        evidence.negative_controls.member = {
          ui_owner_note_visible: true,
          ui_approve_buttons: 0,
          ui_reject_buttons: 0,
          ui_resume_buttons: 0,
          api_list_status: memberList.status(),
          api_approve_status: memberApprove.status(),
          api_reject_status: memberReject.status(),
          api_resume_status: memberResume.status(),
          page_errors: memberErrors,
        };
      } finally {
        await memberContext.close();
      }
    } finally {
      await memberApi.dispose();
    }

    // Cross-tenant user cannot read or start workflows in the owner workspace.
    const foreignApi = await playwrightRequest.newContext({ baseURL: backendOrigin });
    let foreignWorkspaceId = "";
    try {
      const foreignRegister = await foreignApi.post(`${api}/auth/register`, {
        headers: originHeader,
        data: { email: `p72-browser-foreign-${Date.now()}@example.test`, password: "P72-browser-foreign-password!" },
      });
      expect(foreignRegister.status()).toBe(201);
      const foreignWorkspace = await foreignApi.post(`${api}/workspaces`, {
        headers: originHeader, data: { name: "P7.2 Separate Tenant Workspace" },
      });
      expect(foreignWorkspace.status()).toBe(201);
      foreignWorkspaceId = (await foreignWorkspace.json()).id as string;
      const foreignList = await foreignApi.get(wfBaseUrl);
      const foreignStart = await foreignApi.post(wfBaseUrl, {
        headers: { ...originHeader, "Idempotency-Key": "p72-browser-foreign-start" },
        data: { objective: "Cross-tenant start must fail", run_id: 7001 },
      });
      const foreignDetail = await foreignApi.get(`${wfBaseUrl}/${pendingId}`);
      const foreignApprove = await foreignApi.post(`${wfBaseUrl}/${pendingId}/approve`, {
        headers: originHeader, data: { reason: "Cross-tenant approval" },
      });
      expect(foreignList.status()).toBe(404);
      expect(foreignStart.status()).toBe(404);
      expect(foreignDetail.status()).toBe(404);
      expect(foreignApprove.status()).toBe(404);
      evidence.negative_controls.cross_tenant = {
        list_status: foreignList.status(),
        start_status: foreignStart.status(),
        detail_status: foreignDetail.status(),
        approve_status: foreignApprove.status(),
        foreign_workspace_created: true,
      };
    } finally {
      await foreignApi.dispose();
    }

    // Anonymous access, execute-route absence, OpenAPI, and owner body spoofing.
    const anonApi = await playwrightRequest.newContext({ baseURL: backendOrigin });
    try {
      const anonList = await anonApi.get(wfBaseUrl);
      const anonStart = await anonApi.post(wfBaseUrl, {
        headers: { ...originHeader, "Idempotency-Key": "p72-browser-anon-start" },
        data: { objective: "Anonymous start must fail", run_id: 7001 },
      });
      expect(anonList.status()).toBe(401);
      expect(anonStart.status()).toBe(401);
      const openapiResponse = await anonApi.get(`${backendOrigin}/openapi.json`);
      expect(openapiResponse.status()).toBe(200);
      const openapi = await openapiResponse.json();
      const workflowPaths = Object.keys(openapi.paths || {}).filter(path => path.includes("/workflows"));
      expect(workflowPaths.length).toBeGreaterThan(0);
      expect(workflowPaths.some(path => path.endsWith("/execute"))).toBe(false);

      const executeResponse = await page.request.post(`${wfBaseUrl}/${pendingId}/execute`, {
        headers: originHeader, data: {},
      });
      expect([404, 405]).toContain(executeResponse.status());
      const anonExecute = await anonApi.post(`${wfBaseUrl}/${pendingId}/execute`, {
        headers: originHeader, data: {},
      });
      expect([401, 404, 405]).toContain(anonExecute.status());

      const spoofResponse = await page.request.post(wfBaseUrl, {
        headers: { ...originHeader, "Idempotency-Key": "p72-browser-spoof-1" },
        data: {
          objective: "Spoofed workspace id attempt", run_id: 7001,
          workspace_id: foreignWorkspaceId,
        },
      });
      expect(spoofResponse.status()).toBe(422);
      const finalList = await fetchWorkflowList(page.request, wfBaseUrl);
      expect(finalList.workflows).toHaveLength(3);
      evidence.negative_controls.unauthenticated = {
        list_status: anonList.status(),
        start_status: anonStart.status(),
        execute_status: anonExecute.status(),
      };
      evidence.negative_controls.execute_route = {
        workflow_openapi_paths: workflowPaths.sort(),
        execute_route_in_openapi: false,
        owner_execute_status: executeResponse.status(),
        ui_execute_controls: 0,
      };
      evidence.negative_controls.body_spoofing = { status: spoofResponse.status() };
    } finally {
      await anonApi.dispose();
    }

    // Final persisted state, audit integrity, and zero-write offline harness verification.
    const finalDetails = await Promise.all(
      [firstId, failedId, pendingId].map(id => fetchWorkflowDetail(page.request, wfBaseUrl, id)),
    );
    const statusById = Object.fromEntries(finalDetails.map(detail => [detail.workflow_id, detail.status]));
    expect(statusById[firstId]).toBe("APPROVED");
    expect(statusById[failedId]).toBe("REJECTED");
    expect(statusById[pendingId]).toBe("AWAITING_APPROVAL");
    for (const detail of finalDetails) {
      expect(detail.write_execution).toEqual({
        enabled: false, reason: "P7_1_WRITE_EXECUTION_DISABLED",
      });
      expect(detail.write_execution_enabled).toBe(false);
      expect(detail.audit.chain_valid).toBe(true);
      expect(detail.audit.workspace_chain_valid).toBe(true);
      expect(detail.audit_history.map((event: any) => event.sequence))
        .toEqual(detail.audit_history.map((_event: any, index: number) => index + 1));
      expect(JSON.stringify(detail)).not.toContain(RAW_LOG_SECRET);
    }

    const stateAfterRestart = await (await page.request.get(`${fixture}/state`)).json();
    for (const harnessState of [stateBeforeRestart.harness, stateAfterRestart.harness]) {
      expect(harnessState.write_request_count).toBe(0);
      expect(harnessState.write_ops).toEqual([]);
      for (const op of harnessState.read_ops) expect(READ_ONLY_PROVIDER_OPERATIONS.has(op)).toBe(true);
      expect(harnessState.branches).toEqual(["main"]);
      expect(harnessState.pull_count).toBe(0);
      expect(harnessState.commit_count).toBe(1);
    }
    evidence.harness_after_restart = {
      pid: stateAfterRestart.pid,
      request_count: stateAfterRestart.harness.request_count,
      op_counts: stateAfterRestart.harness.op_counts,
      read_ops: stateAfterRestart.harness.read_ops,
      write_ops: stateAfterRestart.harness.write_ops,
      write_request_count: stateAfterRestart.harness.write_request_count,
      branches: stateAfterRestart.harness.branches,
      pull_count: stateAfterRestart.harness.pull_count,
      commit_count: stateAfterRestart.harness.commit_count,
      proposer_call_count: stateAfterRestart.proposer.call_count,
      proposer_live_calls: stateAfterRestart.proposer.describe.live_calls,
    };
    evidence.final_workflows = finalDetails.map(detail => ({
      workflow_id: detail.workflow_id,
      status: detail.status,
      attempt: detail.attempt,
      proposal_digest: detail.proposal_digest,
      approval_digest: detail.approval_digest,
      approval_decision: detail.approval?.decision ?? null,
      write_execution: detail.write_execution,
      write_execution_enabled: detail.write_execution_enabled,
      audit_history_count: detail.audit_history.length,
      audit_chain_valid: detail.audit.chain_valid,
      workspace_chain_valid: detail.audit.workspace_chain_valid,
    }));
    evidence.zero_github_writes = true;

    const repoStatus = await run("git", ["-C", prep.source_root, "status", "--porcelain"], { cwd: repoRoot });
    expect(repoStatus.stdout.trim()).toBe("");
    const repoHead = await run("git", ["-C", prep.source_root, "rev-parse", "HEAD"], { cwd: repoRoot });
    expect(repoHead.stdout.trim()).toBe(prep.head);
    expect(await readFile(join(prep.source_root, "calculator.py"), "utf8")).toBe("def multiply(a, b):\n    return a + b\n");
    evidence.fixture_repo_unchanged = true;

    // Page-level failed HTTP responses must come only from explicitly accounted sources:
    // the initial unauthenticated session probe (401 GET /api/v1/me), the missing
    // optional favicon on this app (404 /favicon.ico), and the controlled resume-failure
    // start (409 POST .../workflows), and the panel's list of failed CI runs, which the server refuses outside
    // managed evidence mode (409 GET .../workflows/runs; the panel says so, asserted above). All other negative API controls use APIRequestContext
    // or a separate member context and never touch the owner page.
    const allowedPageResponse = (item: { status: number; method: string; url: string }) => {
      let path = "";
      try {
        path = new URL(item.url).pathname;
      } catch {
        return false;
      }
      if (item.status === 401 && item.method === "GET" && path === "/api/v1/me") return true;
      if (item.status === 404 && item.method === "GET" && path === "/favicon.ico") return true;
      if (item.status === 409 && item.method === "POST" && /\/workflows$/.test(path)) return true;
      if (item.status === 409 && item.method === "GET" && /\/workflows\/runs$/.test(path)) return true;
      return false;
    };
    const unexpectedPageResponses = mainResponses.filter(item => !allowedPageResponse(item));
    expect(unexpectedPageResponses, JSON.stringify(mainResponses)).toEqual([]);
    expect(mainResponses.filter(item => item.status === 409 && item.method === "POST")).toHaveLength(1);
    const unexpectedErrors = mainErrors.filter(entry => {
      if (/Failed to load resource: the server responded with a status of 404 \(Not Found\)/.test(entry)
        && entry.includes(`${origin}/favicon.ico`)) return false;
      if (/Failed to load resource: the server responded with a status of 401 \(Unauthorized\)/.test(entry)
        && entry.includes(`${api}/me`)) return false;
      if (/Failed to load resource: the server responded with a status of 409 \(Conflict\)/.test(entry)
        && entry.includes(`${api}/workspaces/`) && entry.includes("/workflows")) return false;
      return true;
    });
    expect(unexpectedErrors).toEqual([]);
    // Console 401/409 resource failures must correspond to an allowed page response with that status.
    // The optional favicon 404 is emitted by the browser at the Next.js origin and does not appear
    // in page.on("response") (confirmed in the Playwright trace network log).
    for (const status of [401, 409]) {
      const hasConsoleEntry = mainErrors.some(entry => entry.includes(`status of ${status}`));
      if (hasConsoleEntry) {
        expect(mainResponses.some(item => item.status === status && allowedPageResponse(item))).toBe(true);
      }
    }
    evidence.page_http_errors = mainResponses;
    evidence.browser_errors = mainErrors;
    evidence.unexpected_browser_errors = unexpectedErrors;
    evidence.unexpected_page_responses = unexpectedPageResponses;
    evidence.screenshots = [...screenshots];
    evidence.trace = "artifacts/p7/p7_2/gate3_trace.zip";
    passed = true;
  } finally {
    if (backendHandle) {
      await stopBackend(backendHandle, backendMeta!);
      backendHandle = null;
    }
    try {
      await context.tracing.stop({ path: tracePath });
    } catch {
      // Tracing may not have started if preparation failed.
    }
    if (prep) {
      try {
        await run(python, ["tests/p7_2_browser_prep.py", "cleanup", prep.db_name], {
          cwd: repoRoot,
          env: { ...process.env, PYTHONPATH: repoRoot },
          timeout: 60_000,
        });
        evidence.cleanup = { database_dropped: true };
      } catch (error) {
        evidence.cleanup = { database_dropped: false, error: String(error).slice(0, 300) };
      }
      evidence.result = passed ? "PASS" : "FAIL_INCOMPLETE";
      evidence.screenshots = [...screenshots];
      evidence.browser_errors = mainErrors;
      evidence.page_http_errors = mainResponses;
      await writeFile(evidencePath, JSON.stringify(evidence, null, 2));
    }
  }
});
