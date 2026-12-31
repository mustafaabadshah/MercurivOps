"""Run a project's own Python tests here, in a container with no network, to see why a check failed.

GitHub job logs cannot be downloaded through Open Connector, so this is where the error text comes from.
"""
import re
import shlex
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path

from foundation.execution.local_app import BUILD_SECONDS, RUN_LIMITS, AppRunError, LocalApp, write_source
from foundation.v3.container_engineering import _redact_container_logs

TEST_FILE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")
# What decides which software gets installed. A change to one of these is not tested here: that would install what
# nobody has read yet.
INSTALLS = re.compile(r"(^|/)(Dockerfile[^/]*|\.dockerignore|requirements[^/]*\.(txt|in)|constraints[^/]*\.txt|pyproject\.toml|"
                      r"setup\.(py|cfg)|Pipfile|environment\.ya?ml|[^/]+\.lock)$", re.IGNORECASE)
TEST_SECONDS = 240  # a project that loads a model needs one to two minutes
STUCK_SECONDS = 60  # a test still running after this prints where it stands
QUICK_SECONDS = 30  # while a chat answer waits; what needs longer is run again from the change card


def change_reason(changed: list[str], exact: bool = False) -> str:
    """Why a prepared change cannot be tested before it is opened, or an empty string."""
    if changed and all(path.lower().endswith(".md") for path in changed):
        return "Only documents change, so the tests here would say nothing about it."
    # A Dockerfile is compared with the old one when the tests start, because most of its lines install nothing.
    found = sorted(path for path in changed if INSTALLS.search(path) and (exact or path.rsplit("/", 1)[-1] != "Dockerfile"))
    return f"This changes what gets installed ({', '.join(found)}). GitHub checks it after the pull request opens." \
        if found else ""


# Lines that install nothing: how the app starts and which folders it owns.
_HARMLESS = re.compile(r"(?:VOLUME|EXPOSE|LABEL|HEALTHCHECK|CMD|ENTRYPOINT)\b.*|"
                       r"RUN\s+(?:mkdir|chown|chmod)\s[^&|;`$<>]*(?:&&\s*(?:mkdir|chown|chmod)\s[^&|;`$<>]*)*", re.IGNORECASE)


def same_installs(old: bytes | None, new: bytes) -> bool:
    """The Dockerfile installs what it did before, so the image that is already here can run the changed code."""
    def steps(recipe: bytes) -> list[str]:
        joined = re.sub(r"\\\r?\n", " ", recipe.decode("utf-8", "replace"))
        lines = [line.strip() for line in joined.splitlines()]
        return [line for line in lines if line and not line.startswith("#") and not _HARMLESS.fullmatch(line)]
    return old is not None and steps(old) == steps(new)


def failed_tests(output: str) -> set[str]:
    return set(re.findall(r"^(?:FAILED|ERROR) (\S+)", output, re.MULTILINE))


def run_tests(app: LocalApp, files: dict[str, bytes], commit: str,
              changed: dict[str, bytes] | None = None, quick: bool = False) -> dict[str, str] | None:
    """``TESTS_PASSED``, ``TESTS_FAILED`` with the end of the output, or ``NOT_RUN`` with the reason.

    ``changed`` lays files that are not on GitHub yet over ``commit``. Only the tests see them: the image is still
    built from ``commit`` alone. Then the old code runs too, in the same image: a prepared change is not blamed for tests
    that fail without it, and ``weak`` says when its own tests pass without it. ``quick`` gives up early and answers
    ``None``: nothing was learned.
    """
    recipes = [path for path in changed or {} if path.rsplit("/", 1)[-1] == "Dockerfile"
               and same_installs(files.get(path), changed[path])]
    changed = {path: data for path, data in (changed or {}).items() if path not in recipes}
    if recipes and not changed:
        return {"state": "NOT_RUN", "detail": "Only the Dockerfile changes. GitHub checks it after the pull request opens."}
    if changed and (reason := change_reason(list(changed), exact=True)):
        return {"state": "NOT_RUN", "detail": reason}
    merged = {**files, **changed}
    if not any(TEST_FILE.search(name) for name in merged):
        return {"state": "NOT_RUN", "detail": "This project has no Python tests to run here."}
    if not app.has(commit):
        app.build(files, commit)
    started, image = time.monotonic(), f"{app.name}-tests"
    with tempfile.TemporaryDirectory(prefix="mercurivops-tests-") as place:
        folder = Path(place)
        write_source(merged, folder / "src")
        (folder / "old").mkdir()
        write_source({path: files[path] for path in changed if path in files}, folder / "old")
        # pytest and the project's own test requirements are added on top of the app's image.
        wanted = "-r requirements-dev.txt" if "requirements-dev.txt" in merged else ""
        copy = "COPY src/requirements*.txt /tmp/wanted/\n" if wanted else ""
        (folder / "Dockerfile").write_text(
            # Packages that the app installed only for its own user (pip install --user) are found by the tests too.
            f"FROM {app.name}:{commit}\nRUN python -m site --user-site > /tmp/user-site || true\nUSER root\n"
            "RUN cp /tmp/user-site \"$(python -c 'import site; print(site.getsitepackages()[0])')/app-user.pth\"; "
            'd=$(cat /tmp/user-site); if [ -d "$d" ]; then while [ "$d" != / ]; do chmod o+x "$d"; d=$(dirname "$d"); done; fi\n'
            f"{copy}"
            f"RUN cd /tmp/wanted 2>/dev/null; python -m pip install --no-cache-dir pytest httpx {wanted}\n"
            # Files the image made itself, such as a trained model, are there for the tests too. The source goes on
            # top and comes last, so nothing of it runs while this is built.
            'RUN mkdir -p /src; [ "$PWD" = / ] || [ "$PWD" = /src ] || cp -r . /src/\nCOPY old/ /old/\nCOPY src/ /src/\n',
            encoding="utf-8")
        try:
            app._docker("build", "--tag", image, str(folder), timeout=QUICK_SECONDS if quick else BUILD_SECONDS)
        except AppRunError as error:
            if quick:
                return None
            return {"state": "NOT_RUN", "detail": f"The tests could not be prepared here. {error}"}
        try:
            result = _run(app, image, merged, quick)
            if changed and result and not (quick and time.monotonic() - started > QUICK_SECONDS):
                return _compare(app, image, files, changed, quick, result)
            return None if changed and quick and result and result["state"] == "TESTS_FAILED" else result
        finally:
            app._docker("rmi", "--force", image, check=False)


def _compare(app: LocalApp, image: str, files: dict[str, bytes], changed: dict[str, bytes], quick: bool,
             result: dict[str, str]) -> dict[str, str] | None:
    """What the same tests say about the code without the change."""
    if result["state"] == "TESTS_PASSED":
        tests = sorted(path for path in changed if TEST_FILE.search(path))
        code = [path for path in changed if path.endswith(".py") and path not in tests]
        before = _run(app, image, files, quick, only=tests, back=code) if tests and code else None
        if before and before["state"] == "TESTS_PASSED":
            return {**result, "weak": f"{', '.join(tests)} also passes without the change, so it does not test it."}
    elif failed := failed_tests(result["detail"]) if result["state"] == "TESTS_FAILED" else set():
        before = _run(app, image, files, quick, back=list(changed))
        if quick and before is None:
            return None
        if before and before["state"] == "TESTS_FAILED" and failed <= failed_tests(before["detail"]):
            return {"state": "NOT_RUN", "detail": "These tests fail here without this change too, so they say nothing about "
                                                  f"it: {', '.join(sorted(failed))[:600]}. GitHub checks it after the pull request opens."}
    return result


def _run(app: LocalApp, image: str, files: dict[str, bytes], quick: bool, only: Sequence[str] = (),
         back: Sequence[str] = ()) -> dict[str, str] | None:
    """One pytest run in a new container. The files in ``back`` are first put back as they were in ``files``."""
    seconds, name = QUICK_SECONDS if quick else TEST_SECONDS, image
    undo = "; ".join(f"cp {shlex.quote('/old/' + path)} {shlex.quote('/src/' + path)}" if path in files
                     else f"rm -f {shlex.quote('/src/' + path)}" for path in back)
    program = ("sh", image, "-c", f'set -e; {undo}; exec python "$@"', "sh") if back else ("python", image)
    # A package installed in the image must not be tested in place of the changed one.
    package = ("--env", "PYTHONPATH=/src/src") if any(path.startswith("src/") for path in files) else ()
    try:
        app._docker("rm", "--force", "--volumes", name, check=False)  # left by a run that was cut off
        done = app._docker("run", "--name", name, "--network", "none", *RUN_LIMITS, "--cpus", "2",
                           "--workdir", "/src",
                           "--env", "PYTHONDONTWRITEBYTECODE=1", *package, "--entrypoint", *program,
                           "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "-o", f"faulthandler_timeout={STUCK_SECONDS}", *only, check=False, timeout=seconds)
    except AppRunError as error:
        if "did not finish" not in str(error):
            raise
        if quick:
            return None
        said = app._docker("logs", "--tail", "60", name, check=False)
        text = _redact_container_logs(f"{said.stdout}\n{said.stderr}".strip(), max_bytes=64_000)[0]
        if re.search(r"^\d+ failed.* in [\d.]+s", text, re.MULTILINE):  # done, only slow to close
            return {"state": "TESTS_FAILED", "detail": text[-3000:]}
        # The lines right after "Timeout" name the place where the test waits.
        where = text.rfind("Timeout (")
        if where < 0 and not re.search(r"^\d+ passed.* in [\d.]+s", text, re.MULTILINE):
            return {"state": "NOT_RUN", "detail": f"The tests need more than {TEST_SECONDS // 60} minutes on this "
                                                  "computer, so they were stopped. GitHub checks it after the pull request opens."}
        tail = text[where:where + 900] if where >= 0 else text[-900:]
        return {"state": "TESTS_FAILED",
                "detail": f"The tests did not finish within {TEST_SECONDS // 60} minutes, so they were stopped. "
                          f"A test probably waits for something that never happens.\n{tail}".strip()}
    finally:
        # The time limit ends only the Docker command, so the container is removed by name.
        app._docker("rm", "--force", "--volumes", name, check=False)
    output = _redact_container_logs(f"{done.stdout}\n{done.stderr}".strip()[-3000:])[0]
    if done.returncode == 0:
        return {"state": "TESTS_PASSED", "detail": output[-300:]}
    if done.returncode == 5:  # pytest's code for "collected nothing"
        return {"state": "NOT_RUN", "detail": "pytest found no tests to run here."}
    return {"state": "TESTS_FAILED", "detail": output}
