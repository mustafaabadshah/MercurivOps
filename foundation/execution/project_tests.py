"""Run a project's own Python tests here, in a container with no network, to see why a check failed.

GitHub job logs cannot be downloaded through Open Connector, so this is where the error text comes from.
"""
import re
import tempfile
from pathlib import Path

from foundation.execution.local_app import BUILD_SECONDS, RUN_LIMITS, AppRunError, LocalApp, write_source
from foundation.v3.container_engineering import _redact_container_logs

TEST_FILE = re.compile(r"(^|/)(test_[^/]+|[^/]+_test)\.py$")
TEST_SECONDS = 600


def run_tests(app: LocalApp, files: dict[str, bytes], commit: str) -> dict[str, str]:
    """``TESTS_PASSED``, ``TESTS_FAILED`` with the end of the output, or ``NOT_RUN`` with the reason."""
    if not any(TEST_FILE.search(name) for name in files):
        return {"state": "NOT_RUN", "detail": "This project has no Python tests to run here."}
    if not app.has(commit):
        app.build(files, commit)
    image = f"{app.name}-tests:{commit}"
    with tempfile.TemporaryDirectory(prefix="mercurivops-tests-") as name:
        folder = Path(name)
        write_source(files, folder / "src")
        # pytest and the project's own test requirements are added on top of the app's image.
        wanted = "-r requirements-dev.txt" if "requirements-dev.txt" in files else ""
        copy = "COPY src/requirements*.txt /tmp/wanted/\n" if wanted else ""
        (folder / "Dockerfile").write_text(
            f"FROM {app.name}:{commit}\nUSER root\n{copy}"
            f"RUN cd /tmp/wanted 2>/dev/null; python -m pip install --no-cache-dir pytest httpx {wanted}\n",
            encoding="utf-8")
        try:
            app._docker("build", "--tag", image, str(folder), timeout=BUILD_SECONDS)
        except AppRunError as error:
            return {"state": "NOT_RUN", "detail": f"The tests could not be prepared here. {error}"}
        try:
            done = app._docker("run", "--rm", "--network", "none", *RUN_LIMITS, "--volume", f"{folder / 'src'}:/src",
                               "--workdir", "/src", "--env", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python",
                               image, "-m", "pytest", "-q", "-p", "no:cacheprovider", check=False,
                               timeout=TEST_SECONDS)
        finally:
            app._docker("rmi", "--force", image, check=False)
    output = _redact_container_logs(f"{done.stdout}\n{done.stderr}".strip()[-3000:])[0]
    if done.returncode == 0:
        return {"state": "TESTS_PASSED", "detail": output[-300:]}
    if done.returncode == 5:  # pytest's code for "collected nothing"
        return {"state": "NOT_RUN", "detail": "pytest found no tests to run here."}
    return {"state": "TESTS_FAILED", "detail": output}
