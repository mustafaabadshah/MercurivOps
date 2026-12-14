"""Controlled Windows P3 GitHub account-first acceptance through the packaged Tauri WebView."""

import argparse
import hashlib
import http.cookiejar
import os
import socket
import sys
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPCookieProcessor, build_opener

from native_mage_workflow import (
    API,
    EXE,
    PASSWORD,
    ROOT,
    WEB_ORIGIN,
    Native,
    exchange,
    fixture_directory,
    owned_process,
    until,
)

GITHUB_EMAIL = "desktop-github@example.test"


def run_github_workflow(native: Native) -> None:
    observer = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def api(path, body=None, *, expected=200, timeout=10, method=None):
        status, payload = exchange(
            observer,
            method or ("POST" if body is not None else "GET"),
            API + path,
            body,
            headers={"Origin": WEB_ORIGIN},
            timeout=timeout,
        )
        assert status in (expected if isinstance(expected, tuple) else (expected,)), f"{path}: {status}"
        return payload

    def mark(phase: str) -> None:
        print(phase, flush=True)

    # 1. Launch & authenticate
    native.start()
    native.sees("Sign in")
    native.click("New here? Create an account")
    native.fill("input[name=email]", GITHUB_EMAIL)
    native.fill("input[name=password]", PASSWORD)
    native.click("Create account")
    native.sees("What can I help with?")
    api("/api/v1/auth/login", {"email": GITHUB_EMAIL, "password": PASSWORD})
    workspace, = api("/api/v1/workspaces")
    base = "/workspaces/" + workspace["id"]
    api("/api/v1" + base + "/model", {"provider": "local"}, method="PUT")
    mark("A native packaged launch and authentication")

    # 2. Open Connectors, connect controlled GitHub account, and select repository access
    native.click("Connectors", "nav[aria-label=Workspace] button")
    native.click(None, "button[aria-label='Connect GitHub']")
    native.click("Continue to GitHub", "button")
    native.sees("Open GitHub in browser")
    native.click("Cancel", "[aria-label='Connect GitHub'] button")

    # Complete controlled PKCE OAuth callback via real FastAPI routes using the same authenticated user
    attempt = api("/api/v1" + base + "/account-authorization/github/start", {}, expected=201)
    parsed = urlsplit(attempt["url"])
    query = parse_qs(parsed.query)
    cb = urlsplit(query["redirect_uri"][0])
    cb_path = f"{cb.path}?state={query['state'][0]}&code=controlled-native-callback"
    with observer.open(API + cb_path, timeout=10) as cb_resp:
        cb_body = cb_resp.read().decode("utf-8", errors="replace")
        assert cb_resp.status == 200 and "Authorization received" in cb_body, cb_body
    completed = api("/api/v1" + base + "/account-authorization/attempts/" + attempt["id"] + "/complete", {})
    assert completed["status"] == "connected", completed
    conns = api("/api/v1" + base + "/connections/v31")["connections"]
    assert len(conns) == 1, conns
    native.click("Connected", "button")
    native.sees("Connected accounts")
    native.click("Refresh", "[aria-label='Connected accounts'] button")
    native.sees("1 verified")
    native.screenshot("github-connected")

    native.click("Manage", "[aria-label='Connected accounts'] button")
    native.sees("Repository access")
    native.select("GitHub account or organization", "9")
    native.click("Allow read access", "[aria-label='GitHub repository access'] button")
    native.sees("Read granted")
    native.screenshot("github-repo-granted")
    mark("B native GitHub OAuth connection and repository grant")

    # 3. General Chat without a project -> select connected repository -> ask engineering question
    native.click("New chat")
    native.click(None, "summary[aria-label='Project context']")
    ctx_val = until(
        lambda: native.script("""
            const sel = [...document.querySelectorAll('select')].find(s =>
              [...s.options].some(o => o.textContent.includes('fixture/repository')));
            if (!sel) return null;
            const opt = [...sel.options].find(o => o.textContent.includes('fixture/repository'));
            return opt ? opt.value : null;
        """),
        "connected repository option in Chat context",
    )
    native.select("Chat context", ctx_val)
    native.fill("#workspace-question", "Summarize the connected GitHub repository")
    native.click(None, "button[aria-label='Send']")
    native.sees("Summarize the connected GitHub repository")
    native.sees("github.account.repository.read", 35)
    native.screenshot("github-chat")
    mark("C native General Chat with connected GitHub repository context")

    # 4. Save context to an optional project
    native.click(None, "summary[aria-label='Project context']")
    native.fill("input[placeholder='Optional new project name']", "Native P3 Project")
    native.click("Save to new project", "button")
    until(
        lambda: len(api("/api/v1" + base + "/projects")) >= 1,
        "persisted Native P3 Project",
    )
    mark("D native optional project association persisted")

    # 5. Restart packaged app and verify persisted project and account state
    native.close()
    native.start()
    native.sees("Sign in")
    native.fill("input[name=email]", GITHUB_EMAIL)
    native.fill("input[name=password]", PASSWORD)
    native.click("Sign in")
    native.element("nav[aria-label=Workspace]")
    native.click("Projects", "nav[aria-label=Workspace] button")
    native.sees("Native P3 Project")
    native.screenshot("github-reopened")
    mark("E native restart and persisted project verification")

    # 6. Disconnect GitHub account and verify subsequent denial
    native.click("Connectors", "nav[aria-label=Workspace] button")
    native.click("Connected", "button")
    native.click("Disconnect", "[aria-label='Connected accounts'] button")
    native.sees("Revoked")
    native.screenshot("github-revoked")
    assert api("/api/v1" + base + "/account-resources")["resources"] == []
    mark("F native GitHub disconnect and denial verified")

    # 7. Managed Composio in-chat AUTH_REQUIRED -> Connect Link -> grant -> automatic continuation
    native.click("Chat", "nav[aria-label=Workspace] button")
    native.click("New chat")
    native.fill("#workspace-question", "Investigate why my latest GitHub CI run failed")
    native.click(None, "button[aria-label='Send']")
    native.sees("Connect github", 20)
    attempt_id = until(
        lambda: native.script(
            "return document.querySelector(\"[aria-label='In-chat authorization required']\")?.getAttribute('data-attempt-id') || null;"
        ),
        "managed auth attempt_id on interrupt card",
    )
    comp = api(f"/api/v1{base}/managed-integrations/attempts/{attempt_id}/complete", {})
    conn_id = comp["connection_id"]
    api(
        f"/api/v1{base}/managed-integrations/{conn_id}/repositories/grant",
        {"installation_id": 9, "repository_id": 31, "repository_full_name": "fixture/repository"},
        expected=201,
    )
    native.sees("CI Investigation for fixture/repository", 20)
    native.screenshot("github-managed-autoresume")
    mark("G native managed Composio in-chat auth and auto-resume verified")


def main() -> None:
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
        env = {
            **os.environ,
            "PYTHONPATH": str(ROOT),
            "MERCURIVOPS_BROWSER_TEST": "1",
            "MERCURIVOPS_ACCOUNT_BROWSER_FIXTURE": "1",
            "MERCURIVOPS_WEB_ORIGIN": WEB_ORIGIN,
            "MERCURIVOPS_DESKTOP_ORIGIN": "http://tauri.localhost",
            "MERCURIVOPS_DATABASE": "sqlite:///" + (state / "browser.sqlite3").as_posix(),
            "MERCURIVOPS_LOCAL_VAULT_DIR": str(state / "vault"),
            "MERCURIVOPS_LOCAL_TOOLS_DIR": str(state / "tools"),
            "MERCURIVOPS_MAGE_CONTROLLED_STATE": str(state / "mage_state.json"),
            "WEBVIEW2_USER_DATA_FOLDER": str(state / "webview2"),
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": "--remote-debugging-port=9228 --remote-debugging-address=127.0.0.1",
        }
        stack.enter_context(owned_process([sys.executable, "-B", "tests/browser_backend.py"], env, state / "backend.log"))
        native = Native(args.evidence, env, state)
        until(lambda: exchange(native.opener, "GET", API + "/health", timeout=1)[0] == 200, "fixture backend", 60)
        stack.enter_context(
            owned_process(
                [str(args.driver), "--port", "4444", "--native-port", "4445", "--native-driver", str(args.edge_driver)],
                env,
                state / "driver.log",
            )
        )
        until(lambda: native.call("GET", "/status", timeout=1), "Tauri WebDriver", 25)
        try:
            run_github_workflow(native)
        except Exception:
            if native.session:
                try:
                    native.screenshot("github-failure")
                except (AssertionError, OSError):
                    pass
            raise
        finally:
            native.close()


if __name__ == "__main__":
    main()
