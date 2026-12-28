"""Gitleaks and Trivy results. The tools are stand-ins here; live runs are recorded in the change description."""
import json
import subprocess

from test_app_run import _commit, _url, fake  # noqa: F401
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.execution import security_scan
from foundation.store import AuditEvent

LEAKS = [{"Description": "Private key", "File": "/src/app.py", "StartLine": 3, "Secret": "REDACTED"}]
TRIVY = {"Results": [{"Target": "requirements.txt", "Vulnerabilities": [
    {"PkgName": "flask", "InstalledVersion": "0.1", "VulnerabilityID": "CVE-1", "Severity": "CRITICAL",
     "FixedVersion": "1.0"}]},
    {"Target": "Dockerfile", "Misconfigurations": [{"Title": "Runs as root", "Severity": "LOW"}]}]}


def _tools(commands, trivy_code=0):
    def run(arguments, timeout):
        commands.append(arguments)
        gitleaks = security_scan.GITLEAKS in arguments
        code = 0 if gitleaks else trivy_code
        return subprocess.CompletedProcess(arguments, code, json.dumps(LEAKS if gitleaks else TRIVY),
                                           "database download failed" if code else "")
    return run


def test_findings_come_back_most_serious_first_and_tools_only_read():
    commands = []
    result = security_scan.scan({"app.py": b"x"}, _tools(commands))
    assert [(item["severity"], item["file"]) for item in result["findings"]] == [
        ("CRITICAL", "requirements.txt"), ("HIGH", "app.py"), ("LOW", "Dockerfile")]
    assert all(tool["ran"] for tool in result["tools"]) and result["total"] == 3
    for command in commands:
        assert ["--pull", "never"] == command[command.index("--pull"):][:2]
        assert any(part.endswith(":/src:ro") for part in command)
    assert commands[0][commands[0].index("--network") + 1] == "none"


def test_a_tool_that_fails_is_not_counted_as_clean():
    result = security_scan.scan({"app.py": b"x"}, _tools([], trivy_code=1))
    assert result["tools"][1] == {"name": "Trivy", "ran": False, "detail": "database download failed"}
    assert [item["tool"] for item in result["findings"]] == ["Gitleaks"]


def test_a_missing_report_is_not_counted_as_clean():
    silent = lambda arguments, timeout: subprocess.CompletedProcess(arguments, 0, "", "")  # noqa: E731
    result = security_scan.scan({"app.py": b"x"}, silent)
    assert [tool["ran"] for tool in result["tools"]] == [False, False] and result["total"] == 0


def test_the_check_is_for_the_shown_commit_and_is_recorded(world, fake, monkeypatch):  # noqa: F811
    first = _commit(world, 1)
    real = security_scan.scan
    monkeypatch.setattr(security_scan, "scan", lambda files: real(files, _tools([])))
    newer = _commit(world, 2)
    assert world.client.post(_url(world, "/scan"), json={"commit": first}).status_code == 409
    response = world.client.post(_url(world, "/scan"), json={"commit": newer})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 3 and response.json()["files"] == 2
    with world.app.state.database() as db:
        [row] = db.query(AuditEvent).filter(AuditEvent.action == "app.scan").all()
    assert row.detail == "ran=Gitleaks,Trivy findings=3"
