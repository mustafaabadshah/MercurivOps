import json
import os
import subprocess
import time
import urllib.request

EXE = r"E:\MM Office\MercurivOps\apps\desktop\src-tauri\target\debug\mercurivops-desktop.exe"
DRV = os.path.expandvars(r"%USERPROFILE%\.cargo\bin\tauri-driver.exe")
EDGE = r"E:\MM Office\MercurivOps\artifacts\m63\tools\edgedriver\msedgedriver.exe"
WD = "http://127.0.0.1:4444"
API = "http://127.0.0.1:8100/api/v1"
ORIGIN = "http://tauri.localhost"
EMAIL = f"native-login-{int(time.time())}@example.test"
PW = "native-desktop-password-123"


def wd(method, path, body=None, timeout=30):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(WD + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode() or "{}")


def http(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Origin": ORIGIN})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def find(sid, css):
    res = wd("POST", f"/session/{sid}/element", {"using": "css selector", "value": css})
    return res["value"]["element-6066-11e4-a52e-4f735466cecf"]


def main():
    http("POST", "/auth/register", {"email": EMAIL, "password": PW})
    driver = subprocess.Popen([DRV, "--port", "4444", "--native-port", "4445", "--native-driver", EDGE],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    sid = None
    try:
        for _ in range(60):
            try:
                wd("GET", "/status", timeout=2)
                break
            except Exception:
                time.sleep(1)
        sid = wd("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "wry", "tauri:options": {"application": EXE}}}}, timeout=60)["value"]["sessionId"]
        time.sleep(3)
        email_el = find(sid, "input[name=email]")
        wd("POST", f"/session/{sid}/element/{email_el}/value", {"text": EMAIL, "value": list(EMAIL)})
        pw_el = find(sid, "input[name=password]")
        wd("POST", f"/session/{sid}/element/{pw_el}/value", {"text": PW, "value": list(PW)})
        submit = find(sid, "button.primary")
        wd("POST", f"/session/{sid}/element/{submit}/click", {})
        body = ""
        for _ in range(25):
            time.sleep(1)
            try:
                b = find(sid, "body")
                body = wd("GET", f"/session/{sid}/element/{b}/text")["value"]
            except Exception:
                body = ""
            if "Sign out" in body or "Invalid" in body:
                break
        print("LOGIN_OK", "Sign out" in body)
        print("LOGIN_ERROR", "Invalid" in body)
        print("BODY_LEN", len(body))
        print("BODY", repr(body[:400]))
    finally:
        if sid:
            try:
                wd("DELETE", f"/session/{sid}")
            except Exception:
                pass
        driver.terminate()
        try:
            driver.wait(timeout=10)
        except Exception:
            driver.kill()


if __name__ == "__main__":
    main()
