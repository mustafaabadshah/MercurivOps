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
const fixture = `${backendOrigin}/__p7_3_fixture`;
const originHeader = { Origin: origin };
const repoRoot = resolve(process.cwd(), "../..");
const evidenceDir = resolve(repoRoot, "artifacts/p7/p7_3_closure");
const browserDir = resolve(evidenceDir, "browser");
const fixtureDir = resolve(browserDir, "browser-fixture");
const tracePath = resolve(browserDir, "p7_3_closure_browser_trace.zip");
const evidencePath = resolve(evidenceDir, "browser_journey_evidence.json");
const python = process.env.MERCURIVOPS_TEST_PYTHON || join(
  repoRoot, ".venv-agent", process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
);
const RAW_LOG_SECRET = "ghp_supersecrettest1234567890";
const FAILED_RUN_ID_TEXT = "9007199254741001";
const JOB_ID_TEXT = "9007199254742001";
const BUGGY_CALCULATOR = "def multiply(a, b):\n    return a + b\n";
const DISABLED_WRITE_BANNER =
  "GitHub write execution is disabled in P7.1 — approval records the human decision only; no branch, commit, or pull request is created.";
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
  if (!line) throw new Error("P7.3 closure browser prep did not print fixture JSON.");
  return JSON.parse(line) as Prep;
}

function backendEnv(prep: Prep, label: string): Record<string, string | undefined> {
  const env: Record<string, string | undefined> = { ...process.env };
  for (const key of Object.keys(env)) {
    if (key.startsWith("MERCURIVOPS_")) delete env[key];
  }
  for (const key of [
    "COMPOSIO_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY",
    "GOOGLE_API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "OMNIROUTE_API_KEY",
  ]) {
    delete env[key];
  }
  return {
    ...env,
    PYTHONPATH: repoRoot,
    P73_DATABASE_URL: prep.database_url,
    P73_PORT: String(backendPort),
    P73_WORKER_NAME: label,
    P73_SOURCE_ROOT: prep.source_root,
    P73_HARNESS_HEAD: prep.head,
    P73_WORKSPACE_BASE: prep.workspace_base,
    P73_ENABLE_FIXTURES: "1",
    P73_LEASE_SECONDS: "300",
    P73_PROPOSER_DELAY_SECONDS: "0",
    P73_INCLUDE_EDITS: "1",
    MERCURIVOPS_ENCRYPTION_KEY: prep.encryption_key,
    MERCURIVOPS_LOCAL_VAULT_DIR: join(prep.workspace_base, "vault"),
    MERCURIVOPS_WEB_ORIGIN: origin,
    MERCURIVOPS_AUTH_METHODS: "local",
    MERCURIVOPS_PERSISTENCE_MODE: "test",
    GITHUB_WEBHOOK_SECRET: "p73-closure-browser-webhook",
  };
}

async function waitHealth(child: ChildProcess, logPath: string, timeoutMs = 180_000) {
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
  throw new Error(`P7.3 closure backend did not become ready at ${backendOrigin}/health. Log tail: ${tail}`);
}

async function startBackend(prep: Prep, label: string, logName: string, role: string) {
  try {
    const existing = await fetch(`${backendOrigin}/health`, { signal: AbortSignal.timeout(600) });
    await existing.body?.cancel();
    if (existing.ok) throw new Error(`A server is already listening at ${backendOrigin}.`);
  } catch (error) {
    if (String(error).includes("already listening")) throw error;
  }
  const logPath = join(browserDir, logName);
  const logHandle = await open(logPath, "w");
  const started = Date.now();
  let child: ChildProcess;
  try {
    child = spawn(python, ["tests/p7_3_closure_server.py"], {
      cwd: repoRoot,
      env: backendEnv(prep, label),
      stdio: ["ignore", logHandle.fd, logHandle.fd],
      windowsHide: true,
    });
  } finally {
    await logHandle.close();
  }
  if (!child.pid) throw new Error("Failed to spawn P7.3 closure backend process.");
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
  return {
    handle,
    meta: {
      role, worker: label, pid: serverPid ?? handle.pid,
      launcher_pid: handle.pid, server_pid: serverPid, port: backendPort,
      startup_seconds: handle.startupSeconds, log_file: logName,
    },
  };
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
    .getByRole("button", { name: "Projects", exact: true }).click();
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

async function fetchWorkflowDetailRaw(
  request: APIRequestContext, wfBaseUrl: string, workflowId: string, timeout = 120_000,
) {
  const response = await request.get(`${wfBaseUrl}/${workflowId}`, { timeout });
  expect(response.status()).toBe(200);
  const rawText = await response.text();
  return { rawText, detail: JSON.parse(rawText) };
}

async function fetchWorkflowDetail(
  request: APIRequestContext, wfBaseUrl: string, workflowId: string, timeout = 120_000,
) {
  return (await fetchWorkflowDetailRaw(request, wfBaseUrl, workflowId, timeout)).detail;
}

function expectHarnessReadOnly(
  harnessState: any,
  label: string,
  options: { requireReadLogs?: boolean } = {},
) {
  expect(harnessState.write_request_count, label).toBe(0);
  expect(harnessState.write_ops, label).toEqual([]);
  expect(harnessState.branches, label).toEqual(["main"]);
  expect(harnessState.pull_count, label).toBe(0);
  expect(harnessState.commit_count, label).toBe(1);
  for (const op of harnessState.read_ops as string[]) {
    expect(HARNESS_READ_OPS.has(op), `${label}: unexpected harness read op ${op}`).toBe(true);
  }
  for (const op of Object.keys(harnessState.op_counts ?? {})) {
    expect(HARNESS_READ_OPS.has(op), `${label}: unexpected harness op ${op}`).toBe(true);
  }
  if (options.requireReadLogs !== false) {
    expect(harnessState.read_ops, label).toContain("read_logs");
  }
}

function compactBackendState(state: any) {
  return {
    pid: state.pid,
    worker_name: state.worker_name,
    evidence_mode: state.evidence_mode,
    write_execution_enabled: state.write_execution_enabled,
    live_provider_calls: state.live_provider_calls,
    harness: {
      request_count: state.harness.request_count,
      op_counts: state.harness.op_counts,
      read_ops: state.harness.read_ops,
      write_ops: state.harness.write_ops,
      write_request_count: state.harness.write_request_count,
      branches: state.harness.branches,
      pull_count: state.harness.pull_count,
      commit_count: state.harness.commit_count,
    },
    managed_transport: {
      account_count: state.managed_transport.account_count,
      session_count: state.managed_transport.session_count,
      session_ids: state.managed_transport.session_ids,
      session_call_count: state.managed_transport.session_call_count,
      tool_call_count: state.managed_transport.tool_call_count,
      tool_calls: state.managed_transport.tool_calls,
      tools_used: Array.from(new Set(state.managed_transport.session_calls.map((call: any) => call.slug))).sort(),
      request_count: state.managed_transport.request_count,
    },
    proposer: {
      describe: state.proposer.describe,
      call_count: state.proposer.call_count,
      calls: state.proposer.calls,
    },
  };
}

test("validates the authenticated P7.3 read-only CI investigation journey in the browser against PostgreSQL", async (
  { page, browser, context },
) => {
  test.setTimeout(600_000);
  await mkdir(browserDir, { recursive: true });
  const evidence: Record<string, any> = {
    gate: "P7.3 closure - authenticated Playwright browser journey (PostgreSQL + offline providers)",
    screenshots: [],
    backends: [],
    negative_controls: {},
    browser_errors: [],
    live_provider_calls: false,
    zero_github_writes: false,
  };
  let prep: Prep | null = null;
  let backendHandle: BackendHandle | null = null;
  let backendMeta: Record<string, any> | null = null;
  let passed = false;
  const screenshots: string[] = [];
  const capture = async (browserPage: Page, name: string) => {
    const file = `${name}.png`;
    await browserPage.evaluate(() => window.scrollTo(0, 0)).catch(() => undefined);
    await browserPage.screenshot({ path: join(browserDir, file), animations: "disabled", fullPage: true });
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

    const prepared = await run(python, ["tests/p7_3_closure_prep.py", "prepare", fixtureDir], {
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
      isolated_prefix: "mvo_p73_closure_",
      distinct_from_original_p72_prefix: true,
    };
    evidence.fixture_repo = { head: prep.head, mode: "local git fixture + offline StatefulGitHubHarness + offline Composio session transport" };

    const firstStart = await startBackend(prep, "closure-browser-worker-1", "closure_backend_1.log", "before_restart");
    backendHandle = firstStart.handle;
    backendMeta = firstStart.meta;
    evidence.backends.push(backendMeta);

    // Authenticate the owner through the real UI.
    await page.goto("/");
    await page.getByRole("button", { name: "New here? Create an account" }).click();
    const ownerEmail = `p73-closure-browser-owner-${Date.now()}@example.test`;
    await page.getByLabel("Work email").fill(ownerEmail);
    await page.getByLabel("Password").fill("P73-closure-browser-disposable-password!a1A");
    await page.getByRole("button", { name: "Create account", exact: true }).click();
    await expect(signedInControl(page)).toBeVisible({ timeout: 20_000 });
    const meResponse = await page.request.get(`${api}/me`);
    expect(meResponse.status()).toBe(200);
    const owner = await meResponse.json();

    const workspaceResponse = await page.request.post(`${api}/workspaces`, {
      headers: originHeader, data: { name: "P7.3 Closure Browser Validation Workspace" },
    });
    expect(workspaceResponse.status()).toBe(201);
    const workspace = await workspaceResponse.json();
    const workspaceId = workspace.id as string;
    const projectResponse = await page.request.post(`${api}/workspaces/${workspaceId}/projects`, {
      headers: originHeader, data: { name: "P7.3 Closure Browser Calculator Project" },
    });
    expect(projectResponse.status()).toBe(201);
    const project = await projectResponse.json();
    const projectId = project.id as string;
    const wfBaseUrl = `${api}/workspaces/${workspaceId}/projects/${projectId}/workflows`;

    const bindResponse = await page.request.post(`${fixture}/bind-managed`, {
      headers: originHeader,
      data: { workspace_id: workspaceId, project_id: projectId },
    });
    expect(bindResponse.status()).toBe(200);
    const binding = await bindResponse.json();
    expect(binding.source_type).toBe("github_account_repository");
    expect(binding.head_commit).toBe(prep.head);
    evidence.repository_binding = {
      full_name: binding.full_name,
      github_repository_id: binding.github_repository_id,
      installation_id: binding.installation_id,
      head_commit: binding.head_commit,
      connection_id: binding.connection_id,
      grant_id: binding.grant_id,
      source_type: binding.source_type,
    };

    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(signedInControl(page)).toBeVisible({ timeout: 20_000 });
    await openProjectEngineering(page, workspaceId, projectId);
    const workflow = page.getByRole("region", { name: "P7.1 engineering workflow" });
    await expect(workflow).toBeVisible({ timeout: 20_000 });

    const banner = workflow.getByTestId("workflow-write-disabled-banner");
    await expect(banner).toBeVisible();
    await expect(banner).toContainText(DISABLED_WRITE_BANNER);
    const gapPanel = workflow.getByTestId("workflow-capability-gap");
    await expect(gapPanel).toBeVisible();
    await expect(gapPanel).toContainText("Capability gap: CAPABILITY_GAP_CI_JOB_LOGS");
    await expect(gapPanel).toContainText(
      "CI job logs are not available through Composio's managed read-only tools; no direct API fallback is used.",
    );
    await expect(gapPanel).toContainText(
      "fallback_allowed: false · bypass_allowed: false · managed read-only allowlist unchanged",
    );
    const readonlyNote = workflow.getByTestId("workflow-p73-readonly-note");
    await expect(readonlyNote).toBeVisible();
    await expect(readonlyNote).toContainText("P7.3 read-only CI investigation");
    await expect(workflow.getByRole("button", { name: /execute/i })).toHaveCount(0);
    await expect(workflow.getByRole("button", { name: "Start workflow", exact: true })).toBeVisible();

    // Read-only failed-run discovery via the managed Composio session transport.
    const candidateRunsResponse = await page.request.get(`${wfBaseUrl}/runs`, { timeout: 120_000 });
    expect(candidateRunsResponse.status()).toBe(200);
    const candidateRunsText = await candidateRunsResponse.text();
    expect(candidateRunsText).toMatch(/"id":\s*"9007199254741001"/);
    expect(candidateRunsText).not.toContain(RAW_LOG_SECRET);
    const candidateRunsBody = JSON.parse(candidateRunsText);
    expect(candidateRunsBody.source).toBe("composio_managed_github_read_only");
    expect(candidateRunsBody.evidence_mode).toBe("managed_investigation");
    expect(candidateRunsBody.total_failed_runs).toBe(1);
    expect(candidateRunsBody.runs).toHaveLength(1);
    expect(candidateRunsBody.runs[0].id).toBe(FAILED_RUN_ID_TEXT);
    expect(candidateRunsBody.runs[0].id_text).toBe(FAILED_RUN_ID_TEXT);
    expect(candidateRunsBody.provenance.tools_used).toEqual([
      "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
    ]);
    expect(candidateRunsBody.provenance.execution_mode).toBe("session");
    expect(candidateRunsBody.provenance.managed_execution_used).toBe(true);
    expect(candidateRunsBody.provenance.fallback_allowed).toBe(false);
    expect(candidateRunsBody.provenance.bypass_allowed).toBe(false);
    expect(candidateRunsBody.write_execution_enabled).toBe(false);

    const candidatePanel = workflow.getByTestId("workflow-candidate-runs");
    await expect(candidatePanel).toBeVisible();
    const failedCandidate = candidatePanel.getByRole("listitem").filter({ hasText: `#${FAILED_RUN_ID_TEXT}` });
    await expect(failedCandidate).toBeVisible({ timeout: 30_000 });
    await expect(failedCandidate).toContainText("failure");
    await expect(failedCandidate).toContainText(`id_text ${FAILED_RUN_ID_TEXT}`);
    await expect(candidatePanel).toContainText("source: composio_managed_github_read_only");
    await expect(candidatePanel).toContainText("evidence_mode: managed_investigation");
    // P7.3 correction: discovery and detail use unified typed provenance; the panel
    // resolves the explicit managed flags instead of defaulting missing aliases to false.
    await expect(candidatePanel).toContainText("managed capability used: true");
    await expect(candidatePanel).toContainText("managed execute called: true");
    await expect(candidatePanel).toContainText("fallback_allowed: false");
    await expect(candidatePanel).toContainText("bypass_allowed: false");
    await expect(candidatePanel).toContainText("write_execution_enabled: false");
    await capture(page, "01-initial");
    evidence.browser_ui_initial = {
      write_disabled_banner_visible: true,
      capability_gap_visible: true,
      capability_gap_code: "CAPABILITY_GAP_CI_JOB_LOGS",
      p73_readonly_note_visible: true,
      candidate_failed_run_id_text: FAILED_RUN_ID_TEXT,
      candidate_exact_64bit_id_visible: true,
      candidate_source: "composio_managed_github_read_only",
      no_execute_control: true,
      candidate_api_provenance: {
        source: candidateRunsBody.source,
        evidence_mode: candidateRunsBody.evidence_mode,
        tools_used: candidateRunsBody.provenance.tools_used,
        execution_mode: candidateRunsBody.provenance.execution_mode,
        managed_execution_used: candidateRunsBody.provenance.managed_execution_used,
        fallback_allowed: candidateRunsBody.provenance.fallback_allowed,
        bypass_allowed: candidateRunsBody.provenance.bypass_allowed,
      },
      candidate_panel_ui_managed_capability_used: true,
      candidate_panel_ui_managed_execution_used: true,
      observed_ui_provenance_alias_mismatch: false,
      observation: (
        "Candidate discovery and investigation detail expose unified typed provenance; "
        + "the panel resolves explicit managed flags without inferring Composio use or "
        + "defaulting missing values to false."
      ),
    };

    // Select the discovered failed run, start the workflow from the UI, and wait for the decision gate.
    await failedCandidate.click();
    await expect(workflow.getByLabel("Optional CI run ID")).toHaveValue(FAILED_RUN_ID_TEXT);
    await workflow.getByLabel("Workflow objective").fill(
      "Investigate the failing CI test and prepare a minimal verified fix (browser closure journey)",
    );
    await workflow.getByRole("button", { name: "Start workflow", exact: true }).click();
    await expect(workflow.getByText("AWAITING_APPROVAL", { exact: true }).first()).toBeVisible({ timeout: 90_000 });

    const listAfterFirst = await fetchWorkflowList(page.request, wfBaseUrl);
    expect(listAfterFirst.workflows).toHaveLength(1);
    const firstId = listAfterFirst.workflows[0].workflow_id as string;
    const firstRaw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, firstId);
    const firstBefore = firstRaw.detail;
    expect(firstBefore.status).toBe("AWAITING_APPROVAL");
    expect(firstBefore.contract_version).toBe("p7.3");
    expect(firstBefore.write_execution).toEqual({
      enabled: false, reason: "P7_1_WRITE_EXECUTION_DISABLED",
    });
    expect(firstBefore.write_execution_enabled).toBe(false);
    expect(firstRaw.rawText).toMatch(/"id":\s*"9007199254741001"/);
    expect(firstRaw.rawText).toMatch(/"job_id":\s*"9007199254742001"/);
    expect(firstRaw.rawText).not.toContain(RAW_LOG_SECRET);
    expect(JSON.stringify(firstBefore)).not.toContain(RAW_LOG_SECRET);

    const evidenceBody = firstBefore.evidence;
    expect(evidenceBody.source).toBe("composio_managed_github_read_only");
    expect(evidenceBody.retrieval_source).toBe("composio_managed_github_read_only");
    const provenance = evidenceBody.provenance;
    expect(provenance.managed_capability_used).toBe(true);
    expect(provenance.managed_execute_called).toBe(true);
    expect(provenance.evidence_mode).toBe("managed_investigation");
    expect(provenance.evidence_retrieved_via).toBe("composio_managed_github_read_only");
    const managedProv = provenance.composio_managed;
    expect(managedProv.used).toBe(true);
    expect(managedProv.allowlist_unchanged).toBe(true);
    expect(managedProv.fallback_allowed).toBe(false);
    expect(managedProv.bypass_allowed).toBe(false);
    expect(managedProv.execution_mode).toBe("session");
    expect(managedProv.tool_call_count).toBeGreaterThanOrEqual(6);
    for (const tool of managedProv.tools_used as string[]) {
      expect(EXPECTED_MANAGED_TOOLS.has(tool)).toBe(true);
    }
    for (const requiredTool of [
      "GITHUB_LIST_WORKFLOW_RUNS_FOR_A_REPOSITORY",
      "GITHUB_LIST_JOBS_FOR_A_WORKFLOW_RUN",
      "GITHUB_GET_A_COMMIT",
      "GITHUB_GET_REPOSITORY_CONTENT",
    ]) {
      expect(managedProv.tools_used).toContain(requiredTool);
    }
    expect(managedProv.session_ids.length).toBeGreaterThan(0);
    for (const sid of managedProv.session_ids as string[]) {
      expect(sid.startsWith("csess_p73_closure_")).toBe(true);
    }
    const m50Prov = provenance.m50_github_engine;
    expect(m50Prov.used).toBe(true);
    expect(m50Prov.source).toBe("m50_github_engine");
    expect(m50Prov.operations_used).toEqual(["read_logs"]);
    expect(m50Prov.log_available).toBe(true);
    expect(m50Prov.fallback_allowed).toBe(false);
    expect(m50Prov.bypass_allowed).toBe(false);
    expect(m50Prov.capability_gap_code).toBe("CAPABILITY_GAP_CI_JOB_LOGS");
    expect(provenance.capability_gap_codes).toEqual(["CAPABILITY_GAP_CI_JOB_LOGS"]);
    expect(evidenceBody.log_retrieval_source).toBe("m50_github_engine");
    expect(evidenceBody.log_available).toBe(true);
    expect(evidenceBody.log.retrieved_via).toBe("m50_github_engine");
    expect(evidenceBody.log.source_tool).toBe("read_logs");
    expect(evidenceBody.log_excerpt).toContain("[REDACTED]");
    expect(evidenceBody.log_excerpt).not.toContain(RAW_LOG_SECRET);
    expect(evidenceBody.log_redacted_count).toBeGreaterThanOrEqual(1);
    const ciLogItem = evidenceBody.items.find((item: any) => item.evidence_type === "ci_log");
    expect(ciLogItem.retrieved_via).toBe("m50_github_engine");
    expect(ciLogItem.retrieval_source).toBe("m50_github_engine");
    expect(ciLogItem.source_tool).toBe("read_logs");
    const fileItem = evidenceBody.items.find(
      (item: any) => item.evidence_type === "repository_file" && item.path === "calculator.py",
    );
    expect(fileItem.retrieved_via).toBe("composio_managed_github_read_only");
    expect(fileItem.retrieval_source).toBe("composio_managed_github_read_only");
    expect(fileItem.commit_sha).toBe(prep.head);
    expect(fileItem.availability).toBe("available");
    const jobItem = evidenceBody.items.find((item: any) => item.evidence_type === "workflow_job");
    expect(jobItem.retrieved_via).toBe("composio_managed_github_read_only");

    const proposed = firstBefore.proposed_changes;
    expect(proposed.root_cause).toBe(proposed.diagnosis.likely_root_cause);
    expect(proposed.diagnosis.diagnosis_digest).toBeTruthy();
    expect(proposed.diagnosis.validation.validated).toBe(true);
    expect(proposed.actionable).toBe(true);
    expect(proposed.unexecuted).toBe(true);
    expect(proposed.write_execution_enabled).toBe(false);
    expect(proposed.patch_status).toBe("validated");
    expect(proposed.patch_validation.status).toBe("validated");
    expect(proposed.unified_diff).toContain("-    return a + b");
    expect(proposed.unified_diff).toContain("+    return a * b");
    expect(proposed.proposal_id).toBeTruthy();
    expect(proposed.proposal_digest).toBeTruthy();
    expect(proposed.proposal.base_commit).toBe(prep.head);
    expect(Array.isArray(proposed.approval_operations)).toBe(true);
    expect(proposed.approval_operations.length).toBeGreaterThan(0);

    const verification = firstBefore.test_verification;
    expect(verification.patch_validation.status).toBe("validated");
    expect(verification.verification.verdict).toBe("PASS");
    expect(verification.verification.verified).toBe(true);
    expect(verification.verification.original_preserved).toBe(true);
    expect(Number(verification.baseline_command.exit_code)).not.toBe(0);
    expect(Number(verification.validation_command.exit_code)).toBe(0);
    expect(verification.workspace_mode).toBe("git_worktree");
    expect(verification.workspace_base_revision).toBe(prep.head);
    expect(firstBefore.investigation.contract_version).toBe("p7.3");
    expect(firstBefore.investigation.approval_scope).toBe("proposal_review_only");
    expect(firstBefore.investigation.investigation_digest).toBe(firstBefore.result.investigation_digest);
    expect(firstBefore.result.model_metadata.offline_deterministic).toBe(true);
    expect(firstBefore.result.model_metadata.live_model_call_made).toBe(false);
    expect(firstBefore.audit.chain_valid).toBe(true);
    expect(firstBefore.audit.workspace_chain_valid).toBe(true);
    expect(firstBefore.audit_history.map((event: any) => event.sequence))
      .toEqual(firstBefore.audit_history.map((_event: any, index: number) => index + 1));
    expect(firstBefore.capability_gaps[0].code).toBe("CAPABILITY_GAP_CI_JOB_LOGS");

    const evidenceRegion = workflow.getByRole("region", { name: "Workflow evidence" });
    await expect(evidenceRegion).toContainText("Evidence source: composio_managed_github_read_only");
    await expect(evidenceRegion).toContainText("managed capability used: true");
    await expect(evidenceRegion).toContainText("managed execute called: true");
    await expect(evidenceRegion).toContainText("Failing run: #");
    const displayedFailingRunLine = (await evidenceRegion.innerText())
      .split(/\r?\n/).find(line => line.includes("Failing run: #")) ?? "";
    await expect(workflow.getByTestId("workflow-evidence-provenance")).toContainText(
      "evidence_mode: managed_investigation",
    );
    await expect(workflow.getByTestId("workflow-evidence-provenance")).toContainText(
      "allowlist unchanged: true",
    );
    const m50ProvenancePanel = workflow.getByTestId("workflow-m50-provenance");
    await expect(m50ProvenancePanel).toContainText("M50 GitHub evidence engine");
    await expect(m50ProvenancePanel).toContainText("operations: read_logs");
    await expect(m50ProvenancePanel).toContainText("fallback_allowed: false · bypass_allowed: false");
    await expect(workflow.getByTestId("workflow-m50-log-provenance")).toContainText(
      "CI log provenance: retrieved_via m50_github_engine",
    );
    const logExcerpt = workflow.getByTestId("workflow-log-excerpt");
    await expect(logExcerpt).toBeVisible();
    await expect(logExcerpt).toContainText("[REDACTED]");
    await expect(logExcerpt).not.toContainText(RAW_LOG_SECRET);
    const evidenceItems = workflow.getByTestId("workflow-evidence-items");
    await expect(evidenceItems).toBeVisible();
    await expect(evidenceItems).toContainText("ci_log");
    await expect(evidenceItems).toContainText("retrieved_via: m50_github_engine");
    await expect(evidenceItems).toContainText("repository_file");
    await expect(evidenceItems).toContainText("retrieved_via: composio_managed_github_read_only");

    const proposedRegion = workflow.getByRole("region", { name: "Proposed changes" });
    await expect(proposedRegion).toContainText("No execute control is provided.");
    await expect(workflow.getByTestId("workflow-p73-decision-note")).toContainText(
      "no GitHub write execution path exists",
    );
    await expect(proposedRegion).toContainText("Failure summary:");
    await expect(proposedRegion).toContainText("Root cause:");
    await expect(proposedRegion).toContainText("diagnosis_digest:");
    await expect(workflow.getByTestId("workflow-patch-validation")).toContainText("Patch validation: validated");
    const diff = workflow.getByTestId("workflow-unified-diff");
    await expect(diff).toBeVisible();
    await expect(diff).toContainText("-    return a + b");
    await expect(diff).toContainText("+    return a * b");
    await expect(workflow.getByTestId("workflow-diagnosis-only-notice")).toHaveCount(0);

    const verificationRegion = workflow.getByRole("region", { name: "Test and verification results" });
    await expect(verificationRegion).toContainText("Baseline:");
    await expect(verificationRegion).toContainText("Validation:");
    await expect(verificationRegion).toContainText(
      "Independent verification: PASS (verified: true, original preserved: true)",
    );
    await expect(verificationRegion).toContainText("Workspace mode: git_worktree");

    const approvalRegion = workflow.getByRole("region", { name: "Human approval decision" });
    await expect(approvalRegion.getByRole("button", { name: "Approve decision (no execution)", exact: true }))
      .toBeVisible();
    await expect(approvalRegion.getByRole("button", { name: "Reject proposal", exact: true })).toBeVisible();
    await expect(banner).toBeVisible();
    const auditRegion = workflow.getByRole("region", { name: "Workflow audit history" });
    await expect(auditRegion).toContainText("Workflow chain: valid · Workspace audit chain: valid");
    await expect(auditRegion.locator("ol > li")).toHaveCount(firstBefore.audit_history.length);
    expect(await page.content()).not.toContain(RAW_LOG_SECRET);
    await capture(page, "02-evidence-ready");

    evidence.workflows = {
      first: {
        workflow_id: firstId,
        status_before_restart: firstBefore.status,
        proposal_digest: firstBefore.proposal_digest,
        investigation_digest: firstBefore.investigation.investigation_digest,
        diagnosis_digest: firstBefore.investigation.diagnosis_digest,
        approval_digest: firstBefore.approval_digest,
        audit_count_before_restart: firstBefore.audit_history.length,
        evidence_source: evidenceBody.source,
        evidence_retrieval_source: evidenceBody.retrieval_source,
        provenance: {
          evidence_mode: provenance.evidence_mode,
          managed_capability_used: provenance.managed_capability_used,
          managed_execute_called: provenance.managed_execute_called,
          composio_managed: {
            used: managedProv.used,
            allowlist_unchanged: managedProv.allowlist_unchanged,
            execution_mode: managedProv.execution_mode,
            tool_call_count: managedProv.tool_call_count,
            tools_used: managedProv.tools_used,
            session_ids: managedProv.session_ids,
            fallback_allowed: managedProv.fallback_allowed,
            bypass_allowed: managedProv.bypass_allowed,
          },
          m50_github_engine: {
            used: m50Prov.used,
            source: m50Prov.source,
            operations_used: m50Prov.operations_used,
            log_available: m50Prov.log_available,
            capability_gap_code: m50Prov.capability_gap_code,
            fallback_allowed: m50Prov.fallback_allowed,
            bypass_allowed: m50Prov.bypass_allowed,
          },
        },
        failing_run_id_text: FAILED_RUN_ID_TEXT,
        failing_run_ui_line: displayedFailingRunLine,
        failing_run_ui_exact_64bit_visible: displayedFailingRunLine.includes(FAILED_RUN_ID_TEXT),
        log_retrieval_source: evidenceBody.log_retrieval_source,
        log_redaction_applied: evidenceBody.log_redacted_count,
        raw_log_secret_absent: true,
        unified_diff_expected: true,
        patch_status: proposed.patch_status,
        diagnosis_digest_present: Boolean(proposed.diagnosis.diagnosis_digest),
        verification: {
          verdict: verification.verification.verdict,
          verified: verification.verification.verified,
          original_preserved: verification.verification.original_preserved,
          workspace_mode: verification.workspace_mode,
        },
        capability_gap: firstBefore.capability_gaps.find((gap: any) => gap.code === "CAPABILITY_GAP_CI_JOB_LOGS"),
        audit_chain_valid: firstBefore.audit.chain_valid,
        workspace_chain_valid: firstBefore.audit.workspace_chain_valid,
      },
    };

    // Capture worker 1 provider state, then restart the backend over the same PostgreSQL database.
    const stateBeforeRestart = await (await page.request.get(`${fixture}/state`)).json();
    evidence.worker1_state_before_restart = compactBackendState(stateBeforeRestart);
    expect(stateBeforeRestart.evidence_mode).toBe("managed_investigation");
    expect(stateBeforeRestart.live_provider_calls).toBe(false);
    expect(stateBeforeRestart.write_execution_enabled).toBe(false);
    expect(stateBeforeRestart.proposer.describe.live_calls).toBe(false);
    // The Engineering Explorer UI calls the read-only GitHub status endpoint
    // (/github/status), which reads repo/branches/pulls/workflows/runs from the
    // offline harness; the workflow investigation adds read_logs. No write ops.
    expectHarnessReadOnly(stateBeforeRestart.harness, "worker1_before_restart");
    evidence.harness_read_qualification = {
      browser_ui_github_status_read_ops: stateBeforeRestart.harness.read_ops.filter(
        (op: string) => op !== "read_logs",
      ),
      investigation_read_ops: ["read_logs"],
      write_ops: stateBeforeRestart.harness.write_ops,
      write_request_count: stateBeforeRestart.harness.write_request_count,
      observation: (
        "The Engineering Explorer browser UI reads /github/status, producing "
        + "read-only harness ops (get_repo, list_branches, list_pulls, list_workflows, "
        + "list_runs); only read_logs is added by the P7.3 workflow investigation. "
        + "Zero write ops occurred."
      ),
    };
    expect(stateBeforeRestart.proposer.call_count).toBe(1);
    expect(stateBeforeRestart.managed_transport.tool_calls).toEqual([]);
    expect(stateBeforeRestart.managed_transport.tool_call_count).toBe(0);
    expect(stateBeforeRestart.managed_transport.session_call_count).toBeGreaterThanOrEqual(6);
    for (const call of stateBeforeRestart.managed_transport.session_calls) {
      expect(EXPECTED_MANAGED_TOOLS.has(call.slug)).toBe(true);
    }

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
    const secondStart = await startBackend(prep, "closure-browser-worker-2", "closure_backend_2.log", "after_restart");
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

    // Re-seed the new worker's offline transport account state idempotently (DB rows persist).
    const rebindResponse = await page.request.post(`${fixture}/bind-managed`, {
      headers: originHeader,
      data: { workspace_id: workspaceId, project_id: projectId },
    });
    expect(rebindResponse.status()).toBe(200);
    const rebind = await rebindResponse.json();
    expect(rebind.connection_id).toBe(binding.connection_id);
    expect(rebind.grant_id).toBe(binding.grant_id);
    expect(rebind.head_commit).toBe(prep.head);

    const firstAfterRaw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, firstId);
    const firstAfter = firstAfterRaw.detail;
    expect(firstAfterRaw.rawText).not.toContain(RAW_LOG_SECRET);
    expect(firstAfter.status).toBe("AWAITING_APPROVAL");
    expect(firstAfter.contract_version).toBe("p7.3");
    expect(firstAfter.proposal_id).toBe(firstBefore.proposal_id);
    expect(firstAfter.proposal_digest).toBe(firstBefore.proposal_digest);
    expect(firstAfter.investigation.investigation_digest).toBe(firstBefore.investigation.investigation_digest);
    expect(firstAfter.investigation.diagnosis_digest).toBe(firstBefore.investigation.diagnosis_digest);
    expect(firstAfter.evidence.log_excerpt).toBe(firstBefore.evidence.log_excerpt);
    expect(firstAfter.proposed_changes.unified_diff).toBe(firstBefore.proposed_changes.unified_diff);
    expect(firstAfter.audit_history.length).toBe(firstBefore.audit_history.length);
    expect(firstAfter.audit.chain_valid).toBe(true);
    expect(firstAfter.audit.workspace_chain_valid).toBe(true);

    const stateAfterRestartDetail = await (await page.request.get(`${fixture}/state`)).json();
    evidence.worker2_state_after_detail_before_ui = compactBackendState(stateAfterRestartDetail);
    expect(stateAfterRestartDetail.harness.request_count).toBe(0);
    expect(stateAfterRestartDetail.proposer.call_count).toBe(0);
    expect(stateAfterRestartDetail.managed_transport.session_call_count).toBe(0);
    expect(stateAfterRestartDetail.managed_transport.tool_call_count).toBe(0);

    await openProjectEngineering(page, workspaceId, projectId);
    await expect(workflow).toBeVisible({ timeout: 20_000 });
    await expect(workflow.getByRole("listitem").filter({ hasText: firstId })).toBeVisible({ timeout: 20_000 });
    await workflow.getByRole("listitem").filter({ hasText: firstId }).click();
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(firstId);
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible({ timeout: 20_000 });
    await expect(workflow.getByTestId("workflow-unified-diff")).toContainText("+    return a * b");
    await expect(workflow.getByTestId("workflow-log-excerpt")).toContainText("[REDACTED]");
    await expect(workflow.getByTestId("workflow-log-excerpt")).not.toContainText(RAW_LOG_SECRET);
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    expect(await page.content()).not.toContain(RAW_LOG_SECRET);
    await capture(page, "03-after-restart");
    evidence.restart.browser_session_retained = true;
    evidence.restart.workflow_persisted = true;
    evidence.restart.persisted_detail_digests_unchanged = true;
    evidence.workflows.first.status_after_restart = firstAfter.status;
    evidence.workflows.first.audit_count_after_restart = firstAfter.audit_history.length;

    // Decision-only approval from the UI after restart; must make zero provider/model calls.
    const stateBeforeApprove = await (await page.request.get(`${fixture}/state`)).json();
    await approvalRegion.getByLabel("Approval or rejection reason").fill(
      "Approved in P7.3 closure browser validation (decision only; no execution)",
    );
    await approvalRegion.getByRole("button", { name: "Approve decision (no execution)", exact: true }).click();
    await expect(workflow.getByText(
      "Human approval recorded. Write execution remains disabled; no GitHub branch, commit, or pull request was created.",
      { exact: false },
    )).toBeVisible({ timeout: 30_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("APPROVED", { exact: true })).toBeVisible();
    await expect(approvalRegion).toContainText("Decision: APPROVED");
    await expect(approvalRegion).toContainText("decision_scope: proposal_review_only");
    await expect(approvalRegion).toContainText("execution_permitted: false");
    await expect(approvalRegion).toContainText("write_execution_enabled: false");
    await expect(approvalRegion.getByRole("button", { name: "Approve decision (no execution)", exact: true }))
      .toHaveCount(0);
    await expect(approvalRegion.getByRole("button", { name: "Reject proposal", exact: true })).toHaveCount(0);
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("human_approval_recorded");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    const firstApprovedRaw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, firstId);
    const firstApproved = firstApprovedRaw.detail;
    expect(firstApprovedRaw.rawText).not.toContain(RAW_LOG_SECRET);
    expect(firstApproved.status).toBe("APPROVED");
    expect(firstApproved.approval.decision).toBe("APPROVED");
    expect(firstApproved.approval.decision_scope).toBe("proposal_review_only");
    expect(firstApproved.approval.execution_permitted).toBe(false);
    expect(firstApproved.approval.write_execution_enabled).toBe(false);
    expect(firstApproved.approval.investigation_digest).toBe(firstApproved.investigation.investigation_digest);
    expect(firstApproved.approval_digest).toBeTruthy();
    expect(firstApproved.write_execution.enabled).toBe(false);
    expect(firstApproved.audit.chain_valid).toBe(true);
    expect(firstApproved.audit.workspace_chain_valid).toBe(true);
    expect(firstApproved.audit_history.at(-1).stage).toBe("human_approval_recorded");
    expect(firstApproved.audit_history.filter((event: any) => event.stage === "human_approval_recorded"))
      .toHaveLength(1);
    const stateAfterApprove = await (await page.request.get(`${fixture}/state`)).json();
    expect(stateAfterApprove.harness.request_count).toBe(stateBeforeApprove.harness.request_count);
    expect(stateAfterApprove.proposer.call_count).toBe(stateBeforeApprove.proposer.call_count);
    expect(stateAfterApprove.managed_transport.session_call_count)
      .toBe(stateBeforeApprove.managed_transport.session_call_count);
    expect(stateAfterApprove.managed_transport.tool_call_count).toBe(0);
    await capture(page, "04-approved");
    evidence.workflows.first.status = firstApproved.status;
    evidence.workflows.first.approval_digest = firstApproved.approval_digest;
    evidence.workflows.first.approval_decision = firstApproved.approval.decision;
    evidence.workflows.first.approval_decision_scope = firstApproved.approval.decision_scope;
    evidence.workflows.first.approval_execution_permitted = firstApproved.approval.execution_permitted;
    evidence.workflows.first.approval_write_execution_enabled = firstApproved.approval.write_execution_enabled;
    evidence.workflows.first.audit_history_final = firstApproved.audit_history.length;
    evidence.workflows.first.chain_valid_final = firstApproved.audit.chain_valid;
    evidence.workflows.first.decision_provider_calls_delta = 0;
    evidence.workflows.first.decision_model_calls_delta = 0;

    // Second full read-only investigation on the restarted worker, then reject from the UI.
    const candidatePanel2 = workflow.getByTestId("workflow-candidate-runs");
    const failedCandidate2 = candidatePanel2.getByRole("listitem").filter({ hasText: `#${FAILED_RUN_ID_TEXT}` });
    await expect(failedCandidate2).toBeVisible({ timeout: 30_000 });
    await failedCandidate2.click();
    await expect(workflow.getByLabel("Optional CI run ID")).toHaveValue(FAILED_RUN_ID_TEXT);
    await workflow.getByLabel("Workflow objective").fill(
      "Second investigation after restart for rejection check (browser closure journey)",
    );
    await workflow.getByRole("button", { name: "Start workflow", exact: true }).click();
    await expect(workflow.getByText("AWAITING_APPROVAL", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
    const listAfterSecond = await fetchWorkflowList(page.request, wfBaseUrl);
    expect(listAfterSecond.workflows).toHaveLength(2);
    const secondId = listAfterSecond.workflows
      .map((item: any) => item.workflow_id as string)
      .find(id => id !== firstId) as string;
    expect(secondId).toBeTruthy();
    const secondRaw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, secondId);
    const secondBefore = secondRaw.detail;
    expect(secondRaw.rawText).toMatch(/"id":\s*"9007199254741001"/);
    expect(secondRaw.rawText).not.toContain(RAW_LOG_SECRET);
    expect(secondBefore.status).toBe("AWAITING_APPROVAL");
    expect(secondBefore.contract_version).toBe("p7.3");
    expect(secondBefore.evidence.source).toBe("composio_managed_github_read_only");
    expect(secondBefore.proposed_changes.patch_status).toBe("validated");
    expect(secondBefore.test_verification.verification.verified).toBe(true);
    expect(secondBefore.audit.chain_valid).toBe(true);
    await expect(workflow.getByRole("region", { name: "Workflow status" })).toContainText(secondId);
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("AWAITING_APPROVAL", { exact: true })).toBeVisible({ timeout: 20_000 });
    const stateAfterSecondStart = await (await page.request.get(`${fixture}/state`)).json();
    expectHarnessReadOnly(stateAfterSecondStart.harness, "worker2_after_second_start");
    expect(stateAfterSecondStart.proposer.call_count).toBe(1);
    expect(stateAfterSecondStart.managed_transport.tool_calls).toEqual([]);

    await approvalRegion.getByLabel("Approval or rejection reason").fill(
      "Rejected in P7.3 closure browser validation (decision only)",
    );
    await approvalRegion.getByRole("button", { name: "Reject proposal", exact: true }).click();
    await expect(workflow.getByText("Rejection recorded. Write execution remains disabled.", { exact: false }))
      .toBeVisible({ timeout: 30_000 });
    await expect(workflow.getByRole("region", { name: "Workflow status" })
      .getByText("REJECTED", { exact: true })).toBeVisible();
    await expect(approvalRegion).toContainText("Decision: REJECTED");
    await expect(approvalRegion).toContainText("decision_scope: proposal_review_only");
    await expect(approvalRegion).toContainText("execution_permitted: false");
    await expect(approvalRegion).toContainText("write_execution_enabled: false");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("human_rejection_recorded");
    await expect(workflow.getByRole("region", { name: "Workflow audit history" }))
      .toContainText("Workflow chain: valid · Workspace audit chain: valid");
    const secondRejectedRaw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, secondId);
    const secondRejected = secondRejectedRaw.detail;
    expect(secondRejectedRaw.rawText).not.toContain(RAW_LOG_SECRET);
    expect(secondRejected.status).toBe("REJECTED");
    expect(secondRejected.approval.decision).toBe("REJECTED");
    expect(secondRejected.approval.decision_scope).toBe("proposal_review_only");
    expect(secondRejected.approval.execution_permitted).toBe(false);
    expect(secondRejected.approval.write_execution_enabled).toBe(false);
    expect(secondRejected.approval.investigation_digest).toBe(secondRejected.investigation.investigation_digest);
    expect(secondRejected.approval_digest).toBeNull();
    expect(secondRejected.audit.chain_valid).toBe(true);
    expect(secondRejected.audit.workspace_chain_valid).toBe(true);
    expect(secondRejected.audit_history.at(-1).stage).toBe("human_rejection_recorded");
    expect(secondRejected.audit_history.filter((event: any) => event.stage === "human_rejection_recorded"))
      .toHaveLength(1);
    const stateAfterReject = await (await page.request.get(`${fixture}/state`)).json();
    expect(stateAfterReject.harness.request_count).toBe(stateAfterSecondStart.harness.request_count);
    expect(stateAfterReject.proposer.call_count).toBe(stateAfterSecondStart.proposer.call_count);
    expect(stateAfterReject.managed_transport.session_call_count)
      .toBe(stateAfterSecondStart.managed_transport.session_call_count);
    expect(stateAfterReject.managed_transport.tool_call_count).toBe(0);
    await capture(page, "05-rejected");
    evidence.workflows.second = {
      workflow_id: secondId,
      status: secondRejected.status,
      proposal_digest: secondRejected.proposal_digest,
      approval_digest: secondRejected.approval_digest,
      approval_decision: secondRejected.approval.decision,
      approval_decision_scope: secondRejected.approval.decision_scope,
      approval_execution_permitted: secondRejected.approval.execution_permitted,
      approval_write_execution_enabled: secondRejected.approval.write_execution_enabled,
      audit_history_final: secondRejected.audit_history.length,
      chain_valid_final: secondRejected.audit.chain_valid,
      decision_provider_calls_delta: 0,
      decision_model_calls_delta: 0,
    };

    // Third pending workflow (API) for member/cross-tenant authorization checks.
    const pendingResponse = await page.request.post(wfBaseUrl, {
      headers: { ...originHeader, "Idempotency-Key": "p73-closure-browser-pending-1" },
      data: { objective: "Pending decision for authorization check", run_id: FAILED_RUN_ID_TEXT },
      timeout: 120_000,
    });
    expect(pendingResponse.status()).toBe(201);
    const pendingDetail = await pendingResponse.json();
    const pendingId = pendingDetail.workflow_id as string;
    expect(pendingDetail.status).toBe("AWAITING_APPROVAL");
    expect(pendingDetail.contract_version).toBe("p7.3");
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
        data: {
          email: `p73-closure-browser-member-${Date.now()}@example.test`,
          password: "P73-closure-browser-member-pass!a1",
        },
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
      const memberRuns = await memberApi.get(`${wfBaseUrl}/runs`);
      expect([403, 409]).toContain(memberRuns.status());
      const memberDetail = await memberApi.get(`${wfBaseUrl}/${pendingId}`);
      expect(memberDetail.status()).toBe(200);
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
        memberPage.on("console", entry => {
          if (entry.type() === "error") {
            const location = entry.location();
            memberErrors.push(location?.url ? `console: ${entry.text()} [${location.url}]` : `console: ${entry.text()}`);
          }
        });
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
        await expect(memberWorkflow.getByRole("button", { name: "Reject proposal", exact: true })).toHaveCount(0);
        await expect(memberWorkflow.getByRole("button", { name: "Resume workflow (owner)", exact: true }))
          .toHaveCount(0);
        await expect(memberWorkflow.getByRole("region", { name: "Workflow evidence" }))
          .toContainText("Evidence source: composio_managed_github_read_only");
        await expect(memberWorkflow.getByTestId("workflow-log-excerpt")).toContainText("[REDACTED]");
        const runsUnavailable = memberWorkflow.getByTestId("workflow-runs-unavailable");
        await expect(runsUnavailable).toBeVisible({ timeout: 20_000 });
        const runsUnavailableText = (await runsUnavailable.innerText()).trim();
        expect(runsUnavailableText.length).toBeGreaterThan(0);
        expect(await memberPage.content()).not.toContain(RAW_LOG_SECRET);
        await capture(memberPage, "06-member-readonly");
        const unexpectedMemberErrors = memberErrors.filter(entry => {
          if (/Failed to load resource: the server responded with a status of 404 \(Not Found\)/.test(entry)
            && entry.includes(`${origin}/favicon.ico`)) return false;
          if (/Failed to load resource: the server responded with a status of 401 \(Unauthorized\)/.test(entry)
            && entry.includes(`${api}/me`)) return false;
          if (/Failed to load resource: the server responded with a status of 403 \(Forbidden\)/.test(entry)
            && entry.includes(`${wfBaseUrl}/runs`)) return false;
          return true;
        });
        expect(unexpectedMemberErrors, JSON.stringify(memberErrors)).toEqual([]);
        evidence.negative_controls.member = {
          ui_owner_note_visible: true,
          ui_approve_buttons: 0,
          ui_reject_buttons: 0,
          ui_resume_buttons: 0,
          ui_evidence_source: "composio_managed_github_read_only",
          ui_runs_unavailable_visible: true,
          ui_runs_unavailable_text: runsUnavailableText.slice(0, 300),
          ui_expected_runs_403_console: memberErrors.some(
            entry => entry.includes("status of 403") && entry.includes(`${wfBaseUrl}/runs`),
          ),
          api_list_status: memberList.status(),
          api_runs_status: memberRuns.status(),
          api_detail_status: memberDetail.status(),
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

    // Cross-tenant user cannot read, start, or decide in the owner workspace.
    const foreignApi = await playwrightRequest.newContext({ baseURL: backendOrigin });
    let foreignWorkspaceId = "";
    try {
      const foreignRegister = await foreignApi.post(`${api}/auth/register`, {
        headers: originHeader,
        data: {
          email: `p73-closure-browser-foreign-${Date.now()}@example.test`,
          password: "P73-closure-browser-foreign-pass!a1",
        },
      });
      expect(foreignRegister.status()).toBe(201);
      const foreignWorkspace = await foreignApi.post(`${api}/workspaces`, {
        headers: originHeader, data: { name: "P7.3 Closure Separate Tenant Workspace" },
      });
      expect(foreignWorkspace.status()).toBe(201);
      foreignWorkspaceId = (await foreignWorkspace.json()).id as string;
      const foreignProject = await foreignApi.post(`${api}/workspaces/${foreignWorkspaceId}/projects`, {
        headers: originHeader, data: { name: "P7.3 Closure Separate Tenant Project" },
      });
      expect(foreignProject.status()).toBe(201);
      const foreignProjects = await foreignApi.get(`${api}/workspaces/${workspaceId}/projects`);
      const foreignList = await foreignApi.get(wfBaseUrl);
      const foreignStart = await foreignApi.post(wfBaseUrl, {
        headers: { ...originHeader, "Idempotency-Key": "p73-closure-browser-foreign-start" },
        data: { objective: "Cross-tenant start must fail", run_id: FAILED_RUN_ID_TEXT },
      });
      const foreignDetail = await foreignApi.get(`${wfBaseUrl}/${pendingId}`);
      const foreignApprove = await foreignApi.post(`${wfBaseUrl}/${pendingId}/approve`, {
        headers: originHeader, data: { reason: "Cross-tenant approval" },
      });
      for (const response of [foreignProjects, foreignList, foreignStart, foreignDetail, foreignApprove]) {
        expect([403, 404]).toContain(response.status());
      }
      evidence.negative_controls.cross_tenant = {
        foreign_workspace_created: true,
        owner_projects_status: foreignProjects.status(),
        list_status: foreignList.status(),
        start_status: foreignStart.status(),
        detail_status: foreignDetail.status(),
        approve_status: foreignApprove.status(),
      };
    } finally {
      await foreignApi.dispose();
    }

    // Anonymous access, execute-route absence, OpenAPI, and owner body spoofing.
    const anonApi = await playwrightRequest.newContext({ baseURL: backendOrigin });
    try {
      const anonList = await anonApi.get(wfBaseUrl);
      const anonStart = await anonApi.post(wfBaseUrl, {
        headers: { ...originHeader, "Idempotency-Key": "p73-closure-browser-anon-start" },
        data: { objective: "Anonymous start must fail", run_id: FAILED_RUN_ID_TEXT },
      });
      const anonDetail = await anonApi.get(`${wfBaseUrl}/${pendingId}`);
      expect(anonList.status()).toBe(401);
      expect(anonStart.status()).toBe(401);
      expect(anonDetail.status()).toBe(401);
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
        headers: { ...originHeader, "Idempotency-Key": "p73-closure-browser-spoof-1" },
        data: {
          objective: "Spoofed workspace id attempt", run_id: FAILED_RUN_ID_TEXT,
          workspace_id: foreignWorkspaceId,
        },
      });
      expect(spoofResponse.status()).toBe(422);
      const finalList = await fetchWorkflowList(page.request, wfBaseUrl);
      expect(finalList.workflows).toHaveLength(3);
      evidence.negative_controls.unauthenticated = {
        list_status: anonList.status(),
        start_status: anonStart.status(),
        detail_status: anonDetail.status(),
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

    // Final persisted state, audit integrity, and zero-write offline provider verification.
    const finalDetails: any[] = [];
    for (const finalId of [firstId, secondId, pendingId]) {
      const raw = await fetchWorkflowDetailRaw(page.request, wfBaseUrl, finalId);
      expect(raw.rawText).not.toContain(RAW_LOG_SECRET);
      finalDetails.push(raw.detail);
    }
    const statusById = Object.fromEntries(finalDetails.map(detail => [detail.workflow_id, detail.status]));
    expect(statusById[firstId]).toBe("APPROVED");
    expect(statusById[secondId]).toBe("REJECTED");
    expect(statusById[pendingId]).toBe("AWAITING_APPROVAL");
    for (const detail of finalDetails) {
      expect(detail.contract_version).toBe("p7.3");
      expect(detail.write_execution).toEqual({
        enabled: false, reason: "P7_1_WRITE_EXECUTION_DISABLED",
      });
      expect(detail.write_execution_enabled).toBe(false);
      expect(detail.audit.chain_valid).toBe(true);
      expect(detail.audit.workspace_chain_valid).toBe(true);
      expect(detail.audit_history.map((event: any) => event.sequence))
        .toEqual(detail.audit_history.map((_event: any, index: number) => index + 1));
    }

    const stateAfterFinal = await (await page.request.get(`${fixture}/state`)).json();
    evidence.worker2_state_final = compactBackendState(stateAfterFinal);
    expectHarnessReadOnly(stateBeforeRestart.harness, "final_worker1");
    expectHarnessReadOnly(stateAfterFinal.harness, "final_worker2");
    expect(stateAfterFinal.managed_transport.tool_calls).toEqual([]);
    expect(stateAfterFinal.managed_transport.tool_call_count).toBe(0);
    expect(stateAfterFinal.managed_transport.session_call_count).toBeGreaterThan(0);
    for (const call of stateAfterFinal.managed_transport.session_calls) {
      expect(EXPECTED_MANAGED_TOOLS.has(call.slug)).toBe(true);
    }
    expect(stateAfterFinal.proposer.call_count).toBe(2);
    expect(stateAfterFinal.proposer.describe.live_calls).toBe(false);
    expect(stateAfterFinal.live_provider_calls).toBe(false);
    expect(stateAfterFinal.write_execution_enabled).toBe(false);

    evidence.final_workflows = finalDetails.map(detail => ({
      workflow_id: detail.workflow_id,
      status: detail.status,
      attempt: detail.attempt,
      proposal_digest: detail.proposal_digest,
      approval_digest: detail.approval_digest,
      approval_decision: detail.approval?.decision ?? null,
      approval_decision_scope: detail.approval?.decision_scope ?? null,
      approval_execution_permitted: detail.approval?.execution_permitted ?? null,
      write_execution: detail.write_execution,
      write_execution_enabled: detail.write_execution_enabled,
      audit_history_count: detail.audit_history.length,
      audit_chain_valid: detail.audit.chain_valid,
      workspace_chain_valid: detail.audit.workspace_chain_valid,
      raw_log_secret_absent: true,
    }));
    evidence.zero_github_writes = true;

    const repoStatus = await run("git", ["-C", prep.source_root, "status", "--porcelain"], { cwd: repoRoot });
    expect(repoStatus.stdout.trim()).toBe("");
    const repoHead = await run("git", ["-C", prep.source_root, "rev-parse", "HEAD"], { cwd: repoRoot });
    expect(repoHead.stdout.trim()).toBe(prep.head);
    expect(await readFile(join(prep.source_root, "calculator.py"), "utf8")).toBe(BUGGY_CALCULATOR);
    evidence.fixture_repo_unchanged = true;

    // Page-level failed HTTP responses must come only from explicitly accounted sources:
    // the initial unauthenticated session probe (401 GET /api/v1/me) and the missing
    // optional favicon on this app (404 /favicon.ico).
    const allowedPageResponse = (item: { status: number; method: string; url: string }) => {
      let path = "";
      try {
        path = new URL(item.url).pathname;
      } catch {
        return false;
      }
      if (item.status === 401 && item.method === "GET" && path === "/api/v1/me") return true;
      if (item.status === 404 && item.method === "GET" && path === "/favicon.ico") return true;
      return false;
    };
    const unexpectedPageResponses = mainResponses.filter(item => !allowedPageResponse(item));
    expect(unexpectedPageResponses, JSON.stringify(mainResponses)).toEqual([]);
    expect(mainResponses.filter(item => item.status === 409)).toHaveLength(0);
    const unexpectedErrors = mainErrors.filter(entry => {
      if (/Failed to load resource: the server responded with a status of 404 \(Not Found\)/.test(entry)
        && entry.includes(`${origin}/favicon.ico`)) return false;
      if (/Failed to load resource: the server responded with a status of 401 \(Unauthorized\)/.test(entry)
        && entry.includes(`${api}/me`)) return false;
      return true;
    });
    expect(unexpectedErrors).toEqual([]);
    evidence.page_http_errors = mainResponses;
    evidence.browser_errors = mainErrors;
    evidence.unexpected_browser_errors = unexpectedErrors;
    evidence.unexpected_page_responses = unexpectedPageResponses;
    evidence.screenshots = [...screenshots];
    evidence.trace = "artifacts/p7/p7_3_closure/browser/p7_3_closure_browser_trace.zip";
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
        await run(python, ["tests/p7_3_closure_prep.py", "cleanup", prep.db_name], {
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
