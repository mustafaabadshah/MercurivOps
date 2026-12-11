import json
import os
import subprocess
import time
import urllib.request

EXE = r"E:\MM Office\MercurivOps\apps\desktop\src-tauri\target\debug\mercurivops-desktop.exe"
DRIVER = os.path.expandvars(r"%USERPROFILE%\.cargo\bin\tauri-driver.exe")
MSEDGE = r"E:\MM Office\MercurivOps\artifacts\m63\tools\edgedriver\msedgedriver.exe"
BASE = "http://127.0.0.1:4444"


def call(method, path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode() or "{}")


def main():
    driver = subprocess.Popen([DRIVER, "--port", "4444", "--native-port", "4445", "--native-driver", MSEDGE],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    session_id = None
    try:
        for _ in range(60):
            try:
                call("GET", "/status", timeout=2)
                break
            except Exception:
                time.sleep(1)
        created = call("POST", "/session", {
            "capabilities": {"alwaysMatch": {"browserName": "wry",
                                             "tauri:options": {"application": EXE}}}}, timeout=60)
        session_id = created.get("value", {}).get("sessionId")
        print("SESSION", session_id)
        print("TITLE", call("GET", f"/session/{session_id}/title")["value"])
        text = ""
        for _ in range(20):
            try:
                body = call("POST", f"/session/{session_id}/element", {"using": "css selector", "value": "body"})
                bid = body["value"]["element-6066-11e4-a52e-4f735466cecf"]
                text = call("GET", f"/session/{session_id}/element/{bid}/text")["value"]
            except Exception:
                text = ""
            if text.strip():
                break
            time.sleep(1)
        print("BODY_LEN", len(text))
        print("HAS_MERCURIVOPS", "MercurivOps" in text)
    finally:
        if session_id:
            try:
                call("DELETE", f"/session/{session_id}")
            except Exception:
                pass
        driver.terminate()
        try:
            driver.wait(timeout=10)
        except Exception:
            driver.kill()


if __name__ == "__main__":
    main()
