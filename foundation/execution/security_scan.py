"""Look through one commit's files with Gitleaks and Trivy before it is run.

Each tool runs in its own container, sees the files read only and never runs the repository's code.
A tool that did not finish is reported as not run, never as clean. Secret values are never returned.
"""
import json
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from foundation.execution.local_app import AppRunError, write_source
from foundation.v3.container_engineering import _redact_container_logs

GITLEAKS = "zricethezav/gitleaks:latest"
TRIVY = "aquasec/trivy:latest"
SEVERITY = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "UNKNOWN": 4}
SHOWN = 50
_LIMITS = ("run", "--rm", "--pull", "never", "--memory", "768m", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges")


def _run(arguments: list[str], timeout: float) -> subprocess.CompletedProcess:
    exe = shutil.which("docker")
    if not exe:
        raise AppRunError("Docker is not installed on this computer.")
    try:
        return subprocess.run([exe, *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise AppRunError(f"The check did not finish within {int(timeout / 60)} minutes.") from None


def _finding(tool: str, severity: str, title: str, file: str, line: Any) -> dict[str, Any]:
    return {"tool": tool, "severity": severity if severity in SEVERITY else "UNKNOWN", "title": str(title)[:200],
            "file": str(file).removeprefix("/src/")[:200], "line": line if isinstance(line, int) else 0}


def _gitleaks(source: str, run: Callable) -> list[dict[str, Any]]:
    done = run([*_LIMITS, "--network", "none", "--volume", f"{source}:/src:ro", GITLEAKS, "dir", "/src",
                "--report-format", "json", "--report-path", "-", "--redact", "--no-banner",
                "--exit-code", "0"], 300.0)
    if done.returncode != 0:
        raise AppRunError(done.stderr)
    # Any secret in the code is serious, whatever kind it is.
    return [_finding("Gitleaks", "HIGH", item.get("Description") or item.get("RuleID"), item.get("File", ""),
                     item.get("StartLine")) for item in json.loads(done.stdout)]  # no report is an error, not "clean"


def _trivy(source: str, run: Callable) -> list[dict[str, Any]]:
    # The list of known holes is downloaded once and kept in a volume; the files themselves stay here.
    done = run([*_LIMITS, "--volume", f"{source}:/src:ro", "--volume", "mercurivops-trivy-cache:/root/.cache",
                TRIVY, "fs", "--scanners", "vuln,misconfig", "--format", "json", "--quiet",
                "--disable-telemetry", "--skip-version-check", "--timeout", "14m", "/src"], 900.0)
    if done.returncode != 0:
        raise AppRunError(done.stderr)
    found = []
    for result in json.loads(done.stdout).get("Results") or []:
        file = result.get("Target", "")
        found += [_finding("Trivy", item.get("Severity", ""), f"{item.get('PkgName')} {item.get('InstalledVersion')}: "
                           f"{item.get('VulnerabilityID')}" + (f", fixed in {item['FixedVersion']}"
                                                               if item.get("FixedVersion") else ""), file, 0)
                  for item in result.get("Vulnerabilities") or []]
        found += [_finding("Trivy", item.get("Severity", ""), item.get("Title") or item.get("ID"), file,
                           (item.get("CauseMetadata") or {}).get("StartLine"))
                  for item in result.get("Misconfigurations") or []]
    return found


_BASE_TOOLS = {"pip", "setuptools", "wheel"}  # they come with the base image, not with the project


def scan_image(app: Any, image: str) -> dict[str, Any]:
    """Known holes with a fix in one built image: the base system and the project's packages. The image is read, never started."""
    with tempfile.TemporaryDirectory(prefix="mercurivops-image-") as folder:
        # shortcut: a copy of the whole image on drive C:, give Trivy the files directly when images grow past a few GB.
        app._docker("save", "--output", str(Path(folder) / "image.tar"), image, timeout=600.0)
        done = app._docker(*_LIMITS, "--volume", f"{folder}:/in:ro", "--volume", "mercurivops-trivy-cache:/root/.cache",
                           TRIVY, "image", "--input", "/in/image.tar", "--scanners", "vuln", "--ignore-unfixed", "--format", "json",
                           "--quiet", "--disable-telemetry", "--skip-version-check", "--timeout", "14m", timeout=900.0)
    report = json.loads(done.stdout)
    if not (report.get("Results") or []):
        raise ValueError("Trivy could not read what is in the image.")  # an empty report is not a clean one
    base, own = [], []
    for result in report["Results"]:
        for item in result.get("Vulnerabilities") or []:
            hole = {"name": str(item.get("PkgName"))[:80], "have": str(item.get("InstalledVersion"))[:40], "fix": str(item.get("FixedVersion"))[:60],
                    "severity": item.get("Severity") if item.get("Severity") in SEVERITY else "UNKNOWN", "id": str(item.get("VulnerabilityID"))[:40]}
            # setuptools carries packages of its own inside; no line in requirements.txt changes those.
            mine = result.get("Class") == "lang-pkgs" and hole["name"].lower() not in _BASE_TOOLS and "/_vendor/" not in str(item.get("PkgPath"))
            (own if mine else base).append(hole)
    own.sort(key=lambda hole: (SEVERITY[hole["severity"]], hole["name"]))
    packages: dict[str, dict[str, Any]] = {}  # one line for each package, with its worst hole and every version that fixes one
    for hole in own:
        first = packages.setdefault(hole["name"], dict(hole))
        if hole["fix"] not in first["fix"]:
            first["fix"] += f" and {hole['fix']}"
    serious = [hole for hole in base + own if SEVERITY[hole["severity"]] <= 1]
    return {"total": len(base) + len(own), "serious": len(serious), "base": len(base), "base_serious": sum(SEVERITY[hole["severity"]] <= 1 for hole in base),
            "packages": list(packages.values())[:SHOWN],
            "holes": sorted({f"{hole['name']} ({hole['id']})" for hole in serious})}


def scan(files: dict[str, bytes], run: Callable = _run) -> dict[str, Any]:
    tools, findings = [], []
    with tempfile.TemporaryDirectory(prefix="mercurivops-scan-") as folder:
        write_source(files, Path(folder))
        for name, check in (("Gitleaks", _gitleaks), ("Trivy", _trivy)):
            try:
                found = check(folder, run)
            except (AppRunError, ValueError, AttributeError) as error:
                reason = _redact_container_logs(str(error)[-400:])[0].strip()
                tools.append({"name": name, "ran": False, "detail": reason or "It stopped unexpectedly."})
                continue
            tools.append({"name": name, "ran": True, "detail": ""})
            findings += found
    findings.sort(key=lambda item: (SEVERITY[item["severity"]], item["file"], item["line"]))
    return {"tools": tools, "findings": findings[:SHOWN], "total": len(findings), "files": len(files)}
