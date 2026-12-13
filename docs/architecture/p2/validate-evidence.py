"""Validate captured execution evidence; missing/empty results cannot pass."""
import hashlib
import json
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs/architecture/p2/evidence"


def read(name):
    return json.loads((OUT / name).read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


provenance = read("provenance.json")["files"]
assert provenance
for item in provenance:
    assert digest(ROOT / item["raw_path"]) == item["raw_sha256"], item["raw_path"]
    assert digest(OUT / item["published_path"]) == item["published_sha256"], item["published_path"]

backend = read("final-backend-accounting.json")
assert backend["observed_runner_exit_code"] == 0
assert backend["distinct_cases"] == 586
assert backend["status_counts"] == {"PASS": 586, "FAIL": 0, "ERROR": 0, "SKIP": 0}
executed = ET.parse(OUT / "final-full-backend.xml").findall(".//testcase")
assert len(executed) == 586
assert all(case.find("failure") is None and case.find("error") is None and case.find("skipped") is None for case in executed)
assert read("browser-accounting.json")["backend_integration_status_counts"] == {"PASS": 30, "FAIL": 0, "ERROR": 0, "SKIP": 0}
assert read("browser-reconciliation.json")["counts"] == {"PASS": 32, "FAIL": 0, "ERROR": 0, "SKIP": 0}
browser_latest = {}
for stem in read("browser-reconciliation.json")["selected_runs"]:
    for case in ET.parse(OUT / (stem + ".xml")).findall(".//testcase"):
        browser_latest[(case.get("classname"), case.get("name"))] = all(
            case.find(tag) is None for tag in ("failure", "error", "skipped"))
assert len(browser_latest) == 32 and all(browser_latest.values())
native = read("native-accounting.json")
assert native["status"] == "PASS" and native["runner_exit_code"] == 0
assert digest(ROOT / "apps/desktop/src-tauri/target/debug/mercurivops-desktop.exe") == native["packaged_executable_sha256"]
quality = read("evaluation-not-run.json")
assert quality["real_model_quality"] == "NOT_RUN" and quality["cases"]
assert all(case["status"] == "NOT_RUN" for case in quality["cases"])

manifest = read("source-manifest.json")
for item in manifest["files"]:
    assert digest(ROOT / item["path"]) == item["sha256"], item["path"]
assert not subprocess.check_output([
    "git", "-c", "safe.directory=" + ROOT.as_posix(), "-c", "core.safecrlf=false",
    "diff", "--name-only", manifest["implementation_checkpoint"], "--", "foundation", "apps", "tests", "migrations",
], cwd=ROOT, text=True).strip()

documents = list((ROOT / "docs/architecture/p2").glob("*.md")) + [OUT / "README.md", ROOT / "docs/CURRENT.md", ROOT / "docs/milestones/ROADMAP.md"]
for document in documents:
    for target in re.findall(r"\]\(([^)]+)\)", document.read_text(encoding="utf-8")):
        target = target.strip("<>")
        if target.startswith(("https://", "http://", "#")):
            continue
        path = Path(unquote(urlsplit(target).path).lstrip("/")) if target.startswith("file:///") else document.parent / target.split("#")[0]
        assert path.exists(), (document, target)

assert (OUT / "postgres-cleanup-final.txt").read_text().strip() == "0"
assert (OUT / "postgres-final-state-after-acceptance.txt").read_text().startswith("exited ")
assert read("owned-test-ports.json") == {"count": 0, "status": "OBSERVED", "listening": []}
result = {"status": "PASS", "capture_hashes_verified": len(provenance), "source_files_verified": len(manifest["files"]),
          "documents_checked": len(documents), "backend_cases": 586, "backend_enabled_browser_cases": 32,
          "quality_objectives_not_run": len(quality["cases"]), "native_executable_matches": True,
          "implementation_matches_frozen_revision": True, "leftover_test_databases": 0, "owned_test_listeners": 0}
(OUT / "validation.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
print(json.dumps(result))
