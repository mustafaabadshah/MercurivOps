"""Controlled Windows acceptance through the packaged Tauri WebView."""

import argparse
import base64
import ctypes
import hashlib
import http.cookiejar
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from ctypes import wintypes
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPCookieProcessor, Request, build_opener

ROOT = Path(__file__).resolve().parents[3]
API = "http://127.0.0.1:8100"
WEB_ORIGIN = "http://127.0.0.1:3100"
DRIVER_SERVER = "http://127.0.0.1:4444"
DEBUG_ADDRESS = "127.0.0.1:9228"
EXE = ROOT / "apps/desktop/src-tauri/target/debug/mercurivops-desktop.exe"
ELEMENT = "element-6066-11e4-a52e-4f735466cecf"
EMAIL = "desktop-acceptance@example.test"
PASSWORD = "desktop-fixture-password"
PROMPT = "Inspect and prepare a Mage run"


def exchange(opener, method, url, body=None, *, headers=None, timeout=8):
    request = Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except HTTPError as response:
        payload = None
        if url.startswith(DRIVER_SERVER):
            payload = json.loads(response.read())
        return response.code, payload


def until(check, name, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = check()
        except (URLError, TimeoutError, ConnectionError):
            result = None
        if result:
            return result
        time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {name}")


@contextmanager
def owned_process(args, env, log_path):
    with log_path.open("wb") as log:
        process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, cwd=ROOT,
                                   env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            yield process
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=8)


@contextmanager
def fixture_directory():
    directory = Path(tempfile.mkdtemp(prefix="mercurivops-browser-m63-"))
    try:
        yield directory
    finally:
        def remove():
            try:
                shutil.rmtree(directory)
                return True
            except PermissionError:
                return False

        until(remove, "Windows fixture files to unlock", 12)


class Native:
    def __init__(self, evidence, env, scratch):
        self.opener = build_opener()
        self.evidence = evidence
        self.env = env
        self.scratch = scratch
        self.application = ExitStack()
        self.deadline = time.monotonic() + 420
        self.session = None

    def call(self, method, path, body=None, *, timeout=8):
        if method != "DELETE" and time.monotonic() > self.deadline:
            raise AssertionError("Native acceptance exceeded its deadline")
        status, payload = exchange(self.opener, method, DRIVER_SERVER + path, body, timeout=timeout)
        if status != 200 and status != 204:
            error = (payload or {}).get("value", {}).get("error", "unknown error")
            raise AssertionError(f"WebDriver {method} {path.rsplit('/', 1)[-1]} returned {status}: {error}")
        return payload.get("value") if payload else None

    def start(self):
        child = self.application.enter_context(owned_process([str(EXE)], self.env, self.scratch / "app.log"))
        self.pid = child.pid

        def packaged_page():
            assert child.poll() is None, f"Native app exited with status {child.returncode}"
            status, pages = exchange(self.opener, "GET", "http://" + DEBUG_ADDRESS + "/json/list", timeout=1)
            return status == 200 and any(page["url"].startswith(("http://tauri.localhost/", "https://tauri.localhost/"))
                                         for page in pages)

        until(packaged_page, "packaged WebView2 target", 30)
        data = self.call("POST", "/session", {"capabilities": {"alwaysMatch": {
            "browserName": "webview2", "ms:edgeOptions": {"debuggerAddress": DEBUG_ADDRESS},
        }}}, timeout=55)
        self.session = "/session/" + data["sessionId"]
        self.call("POST", self.session + "/timeouts", {"script": 5_000, "pageLoad": 12_000, "implicit": 0})
        until(lambda: self.call("GET", self.session + "/title") == "MercurivOps", "packaged application title", 15)
        assert self.script("return location.origin") in {"http://tauri.localhost", "https://tauri.localhost"}

    def close(self):
        try:
            if self.session:
                session, self.session = self.session, None
                self.call("DELETE", session)
        finally:
            self.application.close()

    def script(self, script, *args, async_script=False):
        return self.call("POST", self.session + ("/execute/async" if async_script else "/execute/sync"),
                         {"script": script, "args": list(args)})

    def element(self, selector, text=None):
        return until(lambda: self.script("""
            return Array.from(document.querySelectorAll(arguments[0])).find(node =>
              node.checkVisibility({contentVisibilityAuto: true}) && !node.disabled &&
              (arguments[1] === null || node.textContent.trim() === arguments[1])) || null;
        """, selector, text), f"{selector} {text or ''}")[ELEMENT]

    def click(self, text, selector="button"):
        element = self.element(selector, text)
        self.center(element)
        self.call("POST", self.session + f"/element/{element}/click", {})

    def center(self, element):
        self.script("arguments[0].scrollIntoView({block:'center',inline:'nearest'})", {ELEMENT: element})

    def press_tab(self):
        self.script("(document.activeElement || document.body).setAttribute('data-tab-origin', '1')")
        element = self.element("[data-tab-origin='1']")
        self.script("document.querySelector('[data-tab-origin]')?.removeAttribute('data-tab-origin')")
        self.call("POST", self.session + f"/element/{element}/value", {"text": "\ue004"})
        time.sleep(0.05)

    def keyboard_open(self, text, selector="button"):
        element = self.element(selector, text)
        self.script("arguments[0].focus()", {ELEMENT: element})
        assert self.script("return document.activeElement === arguments[0]", {ELEMENT: element})
        self.call("POST", self.session + f"/element/{element}/value", {"text": "\ue007"})

    def window_handle(self):
        user32 = ctypes.windll.user32
        hwnds = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def collect(hwnd, _):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == self.pid and user32.IsWindowVisible(hwnd):
                title = ctypes.create_unicode_buffer(128)
                user32.GetWindowTextW(hwnd, title, len(title))
                if title.value == "MercurivOps":
                    hwnds.append(hwnd)
            return True

        user32.EnumWindows(collect, 0)
        assert hwnds, "MercurivOps window not found"
        return wintypes.HWND(hwnds[0])

    def resize(self, width, height):
        # Restore first: a maximized window ignores size changes. Then drive the
        # WebDriver window rect (CSS/logical units) and correct by the measured
        # gap between outer window size and innerWidth/innerHeight, which makes
        # this safe across DPI scaling, maximized windows and window chrome.
        user32 = ctypes.windll.user32
        hwnd = self.window_handle()
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        inner_width = inner_height = 0.0
        for _ in range(12):
            inner_width = float(self.script("return innerWidth"))
            inner_height = float(self.script("return innerHeight"))
            if abs(inner_width - width) <= 2 and abs(inner_height - height) <= 2:
                break
            rect = self.call("GET", self.session + "/window/rect")
            self.call("POST", self.session + "/window/rect", {
                "x": rect.get("x", 0), "y": rect.get("y", 0),
                "width": max(1, round(rect["width"] + width - inner_width)),
                "height": max(1, round(rect["height"] + height - inner_height)),
            })
        dpr = self.script("return window.devicePixelRatio")
        print(f"resize {width}x{height} -> inner {inner_width}x{inner_height} dpr {dpr}", flush=True)

    def fill(self, selector, value, *, label=None):
        if label:
            element = until(lambda: self.script("""
                const [selector, caption] = arguments;
                const label = [...document.querySelectorAll('label')].find(node =>
                  (node.firstChild?.textContent.trim() === caption || node.querySelector(':scope > .sr-only')?.textContent.trim() === caption) &&
                  node.checkVisibility({contentVisibilityAuto: true}));
                return label?.querySelector(selector) || null;
            """, selector, label), label)[ELEMENT]
        else:
            element = self.element(selector)
        self.center(element)
        self.call("POST", self.session + f"/element/{element}/value", {"text": value})

    def select(self, label, value):
        until(lambda: self.script("""
            const [caption, value] = arguments;
            const label = [...document.querySelectorAll('label')].find(node =>
              (node.firstChild?.textContent.trim() === caption || node.querySelector(':scope > .sr-only')?.textContent.trim() === caption) && node.getClientRects().length);
            const field = label?.querySelector('select');
            if (!field || field.disabled || ![...field.options].some(option => option.value === value)) return false;
            field.value = value;
            field.dispatchEvent(new Event('change', {bubbles: true}));
            return true;
        """, label, value), f"{label} selection")

    def sees(self, text, seconds=35):
        until(lambda: self.script("return document.body.innerText.includes(arguments[0])", text), text, seconds)

    def screenshot(self, name):
        self.script("""
            const style = document.createElement('style');
            style.id = 'fixture-redaction';
            style.textContent = 'input[type=password], input[type=email], .rail-account strong {visibility:hidden!important}';
            document.head.append(style);
        """)
        try:
            image = self.call("GET", self.session + "/screenshot")
            (self.evidence / f"native-{name}.png").write_bytes(base64.b64decode(image))
        finally:
            self.script("document.querySelector('#fixture-redaction')?.remove()")


def run_workflow(native):
    observer = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def api(path, body=None, *, expected=200, timeout=10, method=None):
        status, payload = exchange(observer, method or ("POST" if body is not None else "GET"), API + path, body,
                                   headers={"Origin": WEB_ORIGIN}, timeout=timeout)
        assert status in (expected if isinstance(expected, tuple) else (expected,)), f"{path}: {status}"
        return payload

    def get(path):
        return api("/api/v1" + path)

    def mark(phase):
        print(phase, flush=True)

    def provider_state():
        path = native.scratch / "mage_state.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"trigger_count": 0, "runs": {}}

    def native_session_count():
        database = (native.scratch / "browser.sqlite3").as_uri()
        with closing(sqlite3.connect(database + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]

    native.start()
    native.sees("Sign in")
    native.screenshot("login")
    capability_denials = native.script("""
        const done = arguments[arguments.length - 1];
        const invoke = window.__TAURI_INTERNALS__?.invoke;
        if (typeof invoke !== 'function') return done(null);
        Promise.all(['plugin:fs|read_file', 'plugin:shell|execute', 'plugin:process|exit',
                     'plugin:http|fetch', 'mercurivops_unregistered', 'plugin:window|close']
            .map(command => invoke(command).then(() => false, () => true))).then(done);
    """, async_script=True)
    assert capability_denials == [True] * 6
    invalid_browser_open = native.script("""
        const done = arguments[arguments.length - 1];
        window.__TAURI_INTERNALS__.invoke('open_provider_authorization', {url: arguments[0]})
            .then(() => done(false), () => done(true));
    """, API + "/health", async_script=True)
    assert invalid_browser_open
    native.script("window.open(arguments[0])", API + "/health")
    assert len(native.call("GET", native.session + "/window/handles")) == 1
    native.script("location.assign(arguments[0])", API + "/health")
    native.sees("Sign in")
    assert native.script("return location.hostname") == "tauri.localhost"
    mark("I native bridge denies six commands and blocks popup and top-level navigation")
    native.click("New here? Create an account")
    native.fill("input[name=email]", EMAIL)
    native.fill("input[name=password]", PASSWORD)
    native.click("Create account")
    native.sees("What can I help with?")
    api("/api/v1/auth/login", {"email": EMAIL, "password": PASSWORD})
    assert get("/me")["name"] == EMAIL
    mark("A packaged launch, native registration and authenticated workspace")

    native.click("Projects", "nav[aria-label=Workspace] button")
    native.fill("input[name=url]", "https://github.com/fixture/runtime-manifest")
    native.click("Onboard project")
    native.sees("Project saved.")
    workspace, = get("/workspaces")
    base = "/workspaces/" + workspace["id"]
    api("/api/v1" + base + "/model", {"provider": "local"}, method="PUT")
    project, = get(base + "/projects")
    project_id = project["id"]
    project_path = base + "/projects/" + project_id
    mage = project_path + "/mage"
    mark("B native workspace and project persisted")

    assert native.script("""
        const nodes = [...document.querySelectorAll('a[href], button, select, input, textarea, [tabindex]:not([tabindex="-1"])')]
            .filter(node => !node.disabled && node.getClientRects().length);
        return nodes[0] === document.querySelector('.skip-link');
    """), "skip link must be the first focusable element"
    native.script("document.querySelector('.skip-link').focus()")
    assert native.script("return document.activeElement?.classList.contains('skip-link')")
    assert native.script("return document.activeElement.textContent.trim()") == "Skip to workspace content"
    focused = []
    for _ in range(8):
        native.press_tab()
        focused.append(native.script("""
            return (document.activeElement?.className || '') + '|' + (document.activeElement?.tagName || '') + '|' +
              ((document.activeElement?.textContent || '').trim().slice(0, 30));
        """))
        if native.script("return !!document.activeElement?.closest('nav[aria-label=Workspace]')"):
            break
    else:
        raise AssertionError(f"Tab never reached the workspace navigation: {focused}")
    print("keyboard Tab reached skip link and workspace navigation", flush=True)

    native.click("Connectors", "nav[aria-label=Workspace] button")
    native.click("Advanced provider setup", "summary")
    native.select("Project for Mage connections", project_id)
    native.click("Mage connections", "summary")
    native.fill("input", "Fixture Mage", label="Mage connection name")
    native.fill("input", "https://mage.example.test", label="Mage API server")
    native.fill("input", "fixture-mage-key", label="Mage API key")
    native.click("Save Mage connection")
    native.click("Verify Mage connection")
    native.select("Pipeline", "p1")
    native.click("Grant inspection")
    native.sees("Read grant created.")
    native.click("Grant execution")
    native.sees("Execution grant created.")
    connection, = [c for c in get(base + "/connections/v31")["connections"] if c["provider_id"] == "mage"]
    assert connection["status"] == "CONNECTED" and connection["project_id"] == project_id
    native.screenshot("connections")
    mark("C native connection, discovery and exact grants")

    native.click("Chat", "nav[aria-label=Workspace] button")
    native.click(None, "summary[aria-label='Project context']")
    native.select("Chat context", "project:" + project_id)
    until(lambda: native.script("return document.querySelector('#workspace-question')?.value === ''"), "empty chat composer")
    native.screenshot("empty-chat")
    native.click(None, "button[title='Connected tools']")
    until(lambda: native.script("""
        const region = document.querySelector('[role=region][aria-label="Connected tools"]');
        if (!region) return false;
        return [...region.querySelectorAll('input[type=checkbox]')].some(box =>
          box.checked && (box.closest('label')?.innerText || '').includes('Fixture Mage'));
    """), "Connected tools panel with the Mage account")
    native.screenshot("tools")
    native.click(None, "button[title='Connected tools']")
    until(lambda: not native.script(
        "return !!document.querySelector('[role=region][aria-label=\"Connected tools\"]')"),
        "Connected tools panel to close")
    native.screenshot("chat")
    native.click(None, "summary[aria-label='Response options']")
    native.select("Mode", "execute")
    native.click(None, "summary[aria-label='Response options']")
    native.fill("#workspace-question", PROMPT)
    native.click(None, "button[aria-label='Send']")
    native.sees("Reviewed Mage proposal prepared", 55)
    native.click(None, ".conversation-evidence > summary")
    native.sees("mage.pipeline.inspect · allowed")
    native.element("[role=dialog][aria-label='Approval required']")
    native.screenshot("approval-popup")
    native.click("Review proposal")
    native.sees("Reviewed proposal")
    proposal, = get(mage + "/proposals")["proposals"]
    assert proposal["status"] == "PROPOSED" and proposal["pipeline_uuid"] == "p1"
    conversation, = get(base + "/conversations")
    assert conversation["project_id"] == project_id
    assert get(project_path + "/requirements/revisions")
    for path in ("architectures", "pipelines", "evaluations"):
        assert get(project_path + "/" + path)["latest"]
    bundle = get(project_path + "/artifacts")["latest"]
    assert bundle["bundle_id"] and bundle["artifacts"]
    assert any(artifact["validations"] for artifact in bundle["artifacts"])
    assert get(mage + "/executions")["operations"] == []
    assert provider_state()["trigger_count"] == 0
    native.center(native.element("[data-testid=mage-chat-ops] button", "Approve"))
    native.screenshot("proposal")
    mark("D streamed agent proposal, project context and persisted engineering artifact")

    native.click("Approve", "[data-testid=mage-chat-ops] button")
    native.sees("Owner approval recorded.")
    approved, = get(mage + "/proposals")["proposals"]
    assert approved["status"] == "APPROVED"
    assert (approved["proposal_id"], approved["digest"]) == (proposal["proposal_id"], proposal["digest"])
    assert provider_state()["trigger_count"] == 0
    native.fill("[data-testid=mage-chat-ops] input[type=password]", "fixture-trigger-token")
    native.click("Enqueue")
    native.sees("Enqueued for the governed worker.")
    operation, = get(mage + "/executions")["operations"]
    operation_id = operation["operation_id"]
    assert operation["state"] == "QUEUED"
    assert api("/__fixture/mage-worker", {}, timeout=185)["returncode"] == 0
    receipt, = get(mage + "/executions")["operations"]
    assert receipt["operation_id"] == operation_id and receipt["state"] == "EXECUTED"
    assert receipt["verified"] and receipt["provider_run_id"]
    effect = provider_state()
    assert effect["trigger_count"] == 1
    assert effect["runs"][str(receipt["provider_run_id"])] == {"pipeline_uuid": "p1", "status": "success"}
    mark("E trusted approval, durable queue, independent worker and verified receipt")

    native.click(None, "summary[aria-label='Workspace tools']")
    native.click("Executions", 'nav[aria-label="Workspace tools"] button')
    native.element("[aria-label='Mage executions']")
    native.select("Project for Mage operations", project_id)
    native.sees(operation_id)
    native.sees("verified")
    native.screenshot("executions")
    native.click("Execution details", "summary")
    native.sees(str(receipt["provider_run_id"]))
    native.click("Projects", "nav[aria-label=Workspace] button")
    native.element("h1", "Projects")
    native.click("Advanced engineering", "summary")
    native.select("Project for engineering", project_id)
    native.screenshot("projects-engineering")
    native.element("[aria-label='Comparative architecture explorer']")
    native.screenshot("projects")
    native.click(None, "summary[aria-label='Account']")
    native.click("Settings", ".rail-account button")
    for theme in ("system", "light", "dark"):
        native.select("Appearance", theme)
        until(lambda expected=theme: native.script("return document.documentElement.dataset.theme") == expected, theme)
        native.screenshot(f"settings-{theme}")
    native.close()
    native.start()
    native.sees("Sign in")
    native.fill("input[name=email]", EMAIL)
    native.fill("input[name=password]", PASSWORD)
    native.click("Sign in")
    native.element("nav[aria-label=Workspace]")
    assert native.script("return document.documentElement.dataset.theme") == "dark"
    native.click(conversation["title"], ".rail-history button")
    native.sees(PROMPT)
    persisted = get(base + "/conversations/" + conversation["id"])
    assert persisted["project_id"] == project_id
    assert get(project_path + "/artifacts")["latest"]["bundle_id"] == bundle["bundle_id"]
    assert get(mage + "/proposals")["proposals"][0]["proposal_id"] == proposal["proposal_id"]
    native.click(None, "summary[aria-label='Workspace tools']")
    native.click("Executions", 'nav[aria-label="Workspace tools"] button')
    native.select("Project for Mage operations", project_id)
    native.sees(operation_id)
    mark("F native restart, reauthentication, conversation and receipt recovery")

    native.keyboard_open("Knowledge", "nav[aria-label=Workspace] button")
    native.element("h1", "Knowledge")
    native.keyboard_open(None, "summary[aria-label='Workspace tools']")
    native.keyboard_open("Automations", 'nav[aria-label="Workspace tools"] button')
    native.element("h1", "Automations")
    native.click("New chat")
    native.resize(620, 710)
    until(lambda: native.script("return innerWidth <= 720"), "compact native window")
    native.keyboard_open(None, ".mobile-navigation")
    native.keyboard_open("New chat", ".rail-new")
    assert native.script("""
        const composer = document.querySelector('.conversation-composer');
        const box = composer.getBoundingClientRect();
        return box.top >= 0 && box.bottom <= innerHeight + 1;
    """)
    native.screenshot("compact-chat")
    native.resize(1300, 900)
    until(lambda: native.script("return innerWidth > 720"), "wide native window")
    mark("M shared navigation, keyboard focus and compact composer")

    native.click("Connectors", "nav[aria-label=Workspace] button")
    native.click("Advanced provider setup", "summary")
    native.select("Project for Mage connections", project_id)
    native.click("Mage connections", "summary")
    native.select("Mage connection", connection["connection_id"])
    native.click("Revoke Mage connection")
    native.sees("revoked")
    native.click("New chat")
    native.click(None, "summary[aria-label='Project context']")
    native.select("Chat context", "project:" + project_id)
    native.click(None, "summary[aria-label='Response options']")
    native.select("Mode", "execute")
    native.click(None, "summary[aria-label='Response options']")
    native.fill("#workspace-question", PROMPT)
    native.click(None, "button[aria-label='Send']")
    native.sees("Mage preparation blocked:", 55)
    api("/api/v1" + mage + "/executions", {"connection_id": connection["connection_id"],
        "pipeline_uuid": "p1", "schedule_id": "7", "variables": {}}, expected=(404, 409))
    assert get(mage + "/executions")["operations"] == [receipt]
    assert provider_state() == effect
    sessions = native_session_count()
    native.click(None, "summary[aria-label='Account']")
    native.click("Sign out")
    native.sees("Sign in")
    assert native_session_count() == sessions - 1
    assert exchange(native.opener, "GET", API + "/api/v1/workspaces")[0] == 401
    mark("G native revoke, denied proposal, retained receipt and sign-out")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--driver", type=Path, default=Path.home() / ".cargo/bin/tauri-driver.exe")
    parser.add_argument("--edge-driver", type=Path, default=ROOT / "artifacts/m63/tools/edgedriver/msedgedriver.exe")
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    for port in (8100, 4444, 4445, 9228):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))
    print("Packaged executable SHA-256", hashlib.sha256(EXE.read_bytes()).hexdigest(), flush=True)
    with fixture_directory() as state, ExitStack() as stack:
        env = {**os.environ, "PYTHONPATH": str(ROOT), "MERCURIVOPS_BROWSER_TEST": "1",
               "MERCURIVOPS_WEB_ORIGIN": WEB_ORIGIN, "MERCURIVOPS_DESKTOP_ORIGIN": "http://tauri.localhost",
               "MERCURIVOPS_DATABASE": "sqlite:///" + (state / "browser.sqlite3").as_posix(),
               "MERCURIVOPS_LOCAL_VAULT_DIR": str(state / "vault"),
               "MERCURIVOPS_LOCAL_TOOLS_DIR": str(state / "tools"),
               "MERCURIVOPS_MAGE_CONTROLLED_STATE": str(state / "mage_state.json"),
               "WEBVIEW2_USER_DATA_FOLDER": str(state / "webview2"),
               "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS":
                   "--remote-debugging-port=9228 --remote-debugging-address=127.0.0.1"}
        stack.enter_context(owned_process([sys.executable, "-B", "tests/browser_backend.py"], env, state / "backend.log"))
        native = Native(args.evidence, env, state)
        until(lambda: exchange(native.opener, "GET", API + "/health", timeout=1)[0] == 200, "fixture backend", 60)
        stack.enter_context(owned_process([str(args.driver), "--port", "4444", "--native-port", "4445",
                            "--native-driver", str(args.edge_driver)], env, state / "driver.log"))
        until(lambda: native.call("GET", "/status", timeout=1), "Tauri WebDriver", 25)
        try:
            run_workflow(native)
        except Exception:
            if native.session:
                try:
                    native.screenshot("failure")
                except (AssertionError, OSError):
                    pass
            raise
        finally:
            native.close()


if __name__ == "__main__":
    main()
