"""The daily security check: what counts, whom it tells, and that a check that did not finish is never called clean."""
import json
import time
from types import SimpleNamespace

import pytest
from fastapi import APIRouter

from foundation.audit_log import record_audit
from foundation.execution.local_app import AppRunError
from foundation.execution.security_scan import scan_image
from foundation.routes.app_security import install_app_security_routes, last_check, security_note
from foundation.store import AuditEvent
from tests.test_app_run import _commit, _finish, _url, fake, world  # noqa: F401


def _hole(name, severity, number, fix="2.0"):
    return {"PkgName": name, "InstalledVersion": "1.0", "FixedVersion": fix, "Severity": severity, "VulnerabilityID": f"CVE-{number}"}


def _app(report):
    calls = []
    def docker(*args, **_kwargs):
        calls.append(args)
        return SimpleNamespace(stdout=json.dumps(report), stderr="")
    return SimpleNamespace(_docker=docker, calls=calls)


def test_the_base_system_and_the_projects_packages_are_told_apart():
    app = _app({"Results": [
        {"Class": "os-pkgs", "Vulnerabilities": [_hole("libc", "HIGH", 1), _hole("libc", "LOW", 2)]},
        {"Class": "lang-pkgs", "Vulnerabilities": [_hole("pip", "MEDIUM", 3), _hole("fastapi", "LOW", 4, "1.5"), _hole("fastapi", "CRITICAL", 5),
                                                     {**_hole("jaraco.context", "LOW", 6), "PkgPath": "lib/setuptools/_vendor/jaraco.context-5.3.0.dist-info/METADATA"}]}]})
    found = scan_image(app, "app:1")
    assert (found["total"], found["serious"], found["base"], found["base_serious"]) == (6, 2, 4, 1)
    assert [(item["name"], item["severity"], item["fix"]) for item in found["packages"]] == [("fastapi", "CRITICAL", "2.0 and 1.5")]
    assert found["holes"] == ["fastapi (CVE-5)", "libc (CVE-1)"]
    assert app.calls[0][0] == "save" and "--pull" in app.calls[1] and not any("docker.sock" in part for part in app.calls[1])
    with pytest.raises(ValueError, match="could not read"):
        scan_image(_app({}), "app:1")


def test_new_serious_holes_are_told_once_and_a_failed_check_is_not_clean(world, fake):  # noqa: F811
    commit = _commit(world, 1)
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": commit}))
    project = _url(world, "").removesuffix("/app-run").rsplit("/", 1)[1]
    told, answers = [], []
    def scan(_app, _image):
        if isinstance(answers[0], Exception):
            raise answers.pop(0)
        return {"total": 3, "serious": len(answers[0]), "base": 1, "base_serious": 0, "packages": [], "holes": answers.pop(0)}
    daily = install_app_security_routes(
        APIRouter(), auth=None, get_db=None, authorize_owner=None, record_audit=record_audit, session_factory=world.app.state.database,
        unavailable=lambda: "", app_for=lambda w, p: world.app.state.check_apps.app(w, p),
        alerts=SimpleNamespace(tell=lambda _w, text: told.append(text), deliver=lambda: None), scan=scan)

    def look_again(hours):
        with world.app.state.database() as db:
            for row in db.query(AuditEvent).filter(AuditEvent.action == "app.security"):
                row.recorded_at = int(time.time() - hours * 3600)
            db.commit()
        daily()
        with world.app.state.database() as db:
            return last_check(db, db.query(AuditEvent).first().workspace_id, project)

    answers += [["a (CVE-1)"]]
    first = look_again(0)
    assert len(told) == 1 and "1 new serious security hole with a fix" in told[0]
    assert "1 serious known holes" in security_note(first, commit) and "was not checked yet" in security_note(first, "f" * 40)
    look_again(5)  # not a day old: nothing is asked, or the empty list of answers would fail
    answers += [AppRunError("Trivy is not here")]
    failed = look_again(25)
    assert "do not say that it is clean" in security_note(failed, commit) and len(told) == 1
    answers += [["a (CVE-1)", "b (CVE-2)"]]
    look_again(7)
    assert len(told) == 2 and "1 new" in told[1] and "b (CVE-2)" in told[1]
