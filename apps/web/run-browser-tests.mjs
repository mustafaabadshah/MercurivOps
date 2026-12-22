import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdtemp, rm, unlink } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as pause } from "node:timers/promises";

const integrated = process.argv.includes("--backend");
const args = process.argv.slice(2).filter(arg => arg !== "--backend");
const backendPort = process.env.MERCURIVOPS_TEST_BACKEND_PORT || "8100";
const backendOrigin = `http://127.0.0.1:${backendPort}`;
const children = [];
let directory;

function start(executable, params, options) {
  const child = spawn(executable, params, { stdio: "inherit", windowsHide: true, ...options });
  const stopped = once(child, "exit");
  children.push({ child, stopped });
  return child;
}

async function waitFor(url, server) {
  const deadline = Date.now() + 45_000;
  while (Date.now() < deadline && server.exitCode === null) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(500) });
      await response.body?.cancel();
      if (response.ok && server.exitCode === null) return;
    } catch {
      // The test server has not bound its local port yet.
    }
    await pause(250);
  }
  throw new Error(`The local test server did not become ready at ${url}.`);
}

async function checkFree(url) {
  let listener = false;
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(800) });
    await response.body?.cancel();
    listener = true;
  } catch {
    // A free loopback address has no HTTP server.
  }
  if (listener) throw new Error(`Stop the existing server at ${url} before running isolated browser tests.`);
}

async function removeDatabaseFile(path) {
  for (let attempt = 0; ; attempt++) {
    try {
      await unlink(path);
      return;
    } catch (error) {
      if (error.code === "ENOENT") return;
      if (!["EBUSY", "EPERM"].includes(error.code) || attempt === 9) throw error;
      await pause(100 * (attempt + 1));
    }
  }
}

try {
  await checkFree("http://127.0.0.1:3100");
  if (integrated) {
    await checkFree(`${backendOrigin}/health`);
    directory = await mkdtemp(join(tmpdir(), "mercurivops-browser-"));
    const root = resolve("../..");
    const python = process.env.MERCURIVOPS_TEST_PYTHON || (process.platform === "win32"
      ? join(root, ".venv-agent", "Scripts", "python.exe")
      : join(root, ".venv-agent", "bin", "python"));
    const wantsMage = args.some(arg => arg.includes("mage-workspace.spec.ts"));
    const mageEnv = wantsMage
      ? { MERCURIVOPS_LOCAL_VAULT_DIR: join(directory, "vault"),
          MERCURIVOPS_MAGE_CONTROLLED_STATE: join(directory, "mage_state.json") }
      : {};
    const backend = start(python, ["tests/browser_backend.py"], {
      cwd: root,
      env: { ...process.env, PYTHONPATH: root, MERCURIVOPS_BROWSER_TEST: "1",
        MERCURIVOPS_TEST_BACKEND_PORT: backendPort,
        MERCURIVOPS_WEB_ORIGIN: "http://127.0.0.1:3100",
        MERCURIVOPS_ACCOUNT_BROWSER_FIXTURE: args.some(arg => arg.includes("account-workspace.spec.ts")) ? "1" : "0",
        MERCURIVOPS_P2_BROWSER_FIXTURE: args.some(arg => arg.includes("p2-workspace.spec.ts")) ? "1" : "0",
        MERCURIVOPS_DATABASE: "sqlite:///" + join(directory, "browser.sqlite3").replaceAll("\\", "/"),
        ...mageEnv },
    });
    await waitFor(`${backendOrigin}/health`, backend);
  }
  const server = start(process.execPath, [
    "node_modules/next/dist/bin/next", "start", "--hostname", "127.0.0.1", "--port", "3100",
  ], { env: { ...process.env, NEXT_TELEMETRY_DISABLED: "1" } });
  await waitFor("http://127.0.0.1:3100", server);
  const tests = spawn(process.execPath, [
    "node_modules/@playwright/test/cli.js", "test", ...args,
  ], { stdio: "inherit", windowsHide: true,
    env: { ...process.env, MERCURIVOPS_BROWSER_TEST: integrated ? "1" : "0", MERCURIVOPS_TEST_API_ORIGIN: backendOrigin } });
  const [exitCode] = await once(tests, "exit");
  process.exitCode = exitCode ?? 1;
} finally {
  for (const { child } of children.toReversed()) {
    if (child.exitCode === null) child.kill();
  }
  await Promise.allSettled(children.map(({ stopped }) => stopped));
  if (directory) {
    for (const name of ["browser.sqlite3", "browser.sqlite3-wal", "browser.sqlite3-shm", "browser.sqlite3-journal"]) {
      await removeDatabaseFile(join(directory, name));
    }
    await rm(directory, { recursive: true, force: true });
  }
}
