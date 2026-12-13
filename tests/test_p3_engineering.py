import base64
import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from langchain_core.messages import AIMessage
from test_m63_1_chat_exclusions import _capture

from foundation.v3.credential_http import credential_http
from foundation.v3.github_account import GitHubAccountDenied, GitHubReadUnavailable
from foundation.v3.github_account_connector import CAPABILITY_ID, ReadInput
from foundation.v3.safe_fetch import SafeFetchGateway
from tests.test_p3_github_account_routes import SELECTION, connected
from tests.test_p3_github_reads import provider
from tests.test_product_account_oauth import isolated as isolated


@pytest.mark.parametrize(("kind", "path", "body", "expected"), [
    ("metadata", "", {"id": 31, "full_name": "fixture/repository", "default_branch": "main", "url": "https://untrusted.test"}, "full_name"),
    ("branches", "/branches", [{"name": "main", "commit": {"sha": "a" * 40}}], "sha"),
    ("commits", "/commits", [{"sha": "a" * 40, "commit": {"message": "not exposed"}}], "sha"),
    ("pull_requests", "/pulls", [{"number": 4, "title": "Repair CI", "body": "not exposed"}], "number"),
    ("workflows", "/actions/workflows", {"workflows": [{"id": 7, "path": ".github/workflows/ci.yml"}]}, "path"),
    ("runs", "/actions/runs", {"workflow_runs": [{"id": 42, "head_sha": "a" * 40, "conclusion": "failure", "logs_url": "not exposed"}]}, "head_sha"),
    ("checks", "/commits/" + "a" * 40 + "/check-runs", {"check_runs": [{"id": 7, "head_sha": "a" * 40, "conclusion": "failure"}]}, "conclusion"),
])
def test_fixed_engineering_routes_allowlist_fields_and_bind_repository(kind, path, body, expected):
    _, calls, client = provider()
    previous = client.transport

    def transport(request):
        if request.url.path == "/repos/fixture/repository" + path:
            assert request.method == "GET" and request.url.host == "api.github.com"
            assert request.url.params["per_page"] == "20"
            return httpx.Response(200, json=body)
        return previous.handle_request(request)

    client.transport = httpx.MockTransport(transport)
    result = client.engineering(9, 31, kind=kind, commit="a" * 40 if kind == "checks" else None)
    assert result["items"][0][expected] and "not exposed" not in str(result)
    assert "url" not in result["items"][0] and result["untrusted_content"] is True
    assert any(call.url.path == "/user/installations/9/repositories" for call in calls)


def test_unknown_routes_missing_pins_and_write_arguments_fail_closed():
    _, calls, client = provider()
    for kind in ("dispatch", "cancel", "https://untrusted.test", "checks"):
        with pytest.raises(GitHubAccountDenied):
            client.engineering(9, 31, kind=kind)
    assert not calls
    with pytest.raises(ValueError):
        ReadInput(kind="file", connection_id="account", installation_id=9, repository_id=31, path="app.py")
    with pytest.raises(ValueError):
        ReadInput(kind="metadata", connection_id="account", installation_id=9, repository_id=31, token="forbidden")


@pytest.mark.parametrize("excluded", [False, True])
def test_actual_agent_discovers_account_resources_without_exposing_credentials(isolated, monkeypatch, excluded):
    _app, owner, root, _, _, _ = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
    captured = {}
    script = [
        AIMessage(content="", tool_calls=[{"id": "p3-discover", "name": "discover_connector_reads", "args": {"connector_id": "github-account"}}]),
        AIMessage(content="", tool_calls=[{"id": "p3-resources", "name": "invoke_connector_read", "args": {
            "capability_id": CAPABILITY_ID, "arguments": {"kind": "resources"}}}]),
    ]
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: _capture(script, captured))
    response = owner.post(base + "/agent/run", json={"question": "Which connected GitHub repositories may I inspect?",
        "exclude_connection_ids": ["github-account"] if excluded else []})
    assert response.status_code == 200, response.text
    if excluded:
        assert captured["p3-discover"]["capabilities"] == []
        assert captured["p3-resources"]["status"] == "blocked"
        return
    assert captured["p3-discover"]["capabilities"][0]["capability_id"] == CAPABILITY_ID
    evidence = captured["p3-resources"]["result"]["evidence"]
    assert evidence["resources"][0]["repository_id"] == 31
    assert evidence["provider_verified"] is False
    assert "p3-controlled-access" not in str(captured)


def ci_transport(client, monkeypatch, *, location="https://pipelines.actions.githubusercontent.com/controlled.log?sig=one-use-fixture", log="ModuleNotFoundError: No module named 'requests'", mismatched=False, redirect_status=302, compressed=False):
    original = client.transport
    workflow = b"name: CI\njobs:\n  test:\n    steps:\n      - run: pip install pytest\n      - run: pytest\n"
    downloads = []

    def api(request):
        path = request.url.path
        if path == "/repos/fixture/repository/actions/runs":
            return httpx.Response(200, json={"workflow_runs": [{"id": 42, "workflow_id": 7, "head_sha": "a" * 40,
                "status": "completed", "conclusion": "failure", "path": ".github/workflows/ci.yml"}]})
        if path == "/repos/fixture/repository/actions/runs/42":
            return httpx.Response(200, json={"id": 42, "head_sha": "b" * 40 if mismatched else "a" * 40, "repository": {"id": 31}})
        if path == "/repos/fixture/repository/actions/jobs/43":
            return httpx.Response(200, json={"id": 43, "run_id": 42, "head_sha": "a" * 40})
        if path == "/repos/fixture/repository/actions/runs/42/jobs":
            return httpx.Response(200, json={"jobs": [{"id": 43, "run_id": 42, "head_sha": "a" * 40, "conclusion": "failure"}]})
        if path == "/repos/fixture/repository/actions/jobs/43/logs":
            return httpx.Response(redirect_status, headers={"location": location})
        if path == "/repos/fixture/repository/contents/.github/workflows/ci.yml":
            assert request.url.params["ref"] == "a" * 40
            return httpx.Response(200, json={"type": "file", "path": ".github/workflows/ci.yml", "encoding": "base64",
                "size": len(workflow), "sha": hashlib.sha1(b"blob " + str(len(workflow)).encode() + b"\0" + workflow).hexdigest(),
                "content": base64.b64encode(workflow).decode()})
        return original.handle_request(request)

    def download(request):
        assert "Authorization" not in request.headers
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.url.host == "pipelines.actions.githubusercontent.com"
        downloads.append(request)
        if compressed:
            return httpx.Response(200, stream=httpx.ByteStream(b"must-not-be-decompressed"),
                headers={"content-type": "text/plain", "content-encoding": "gzip"})
        return httpx.Response(200, text=log, headers={"content-type": "text/plain"})

    monkeypatch.setattr("foundation.v3.safe_fetch.socket.getaddrinfo", lambda *_args, **_kwargs: [(2, 1, 6, "", ("8.8.8.8", 443))])
    monkeypatch.setattr("foundation.v3.github_account.SafeFetchGateway", lambda **kwargs:
        SafeFetchGateway(**kwargs, transport=httpx.MockTransport(download)))
    client.transport = httpx.MockTransport(api)
    return downloads


@pytest.mark.parametrize("case", ["safe", "secret", "host", "identity", "budget", "rate", "compression"])
def test_logs_bind_job_run_and_commit_and_never_forward_credentials(case, monkeypatch):
    _, _, client = provider()
    downloads = ci_transport(client, monkeypatch,
        location="https://127.0.0.1/metadata" if case == "host" else "https://pipelines.actions.githubusercontent.com/controlled.log?sig=one-use-fixture",
        log="password = 'controlled-sensitive'" if case == "secret" else "known-ci-failure", mismatched=case == "identity",
        redirect_status=429 if case == "rate" else 302, compressed=case == "compression")
    if case == "budget":
        client.remaining_requests = 6
    if case in {"rate", "compression"}:
        with pytest.raises(GitHubReadUnavailable):
            client.job_log(9, 31, run_id=42, job_id=43, commit="a" * 40)
        assert len(downloads) == (1 if case == "compression" else 0)
    elif case in {"host", "identity", "budget"}:
        with pytest.raises((GitHubAccountDenied, GitHubReadUnavailable)):
            client.job_log(9, 31, run_id=42, job_id=43, commit="a" * 40)
        assert downloads == []
    else:
        result = client.job_log(9, 31, run_id=42, job_id=43, commit="a" * 40)
        assert len(downloads) == 1 and "one-use-fixture" not in str(result)
        assert result["redacted"] is (case == "secret")
        assert "controlled-sensitive" not in str(result)
        if case == "safe":
            assert result["content_sha256"] == hashlib.sha256(b"known-ci-failure").hexdigest()


def test_agent_investigation_reads_actual_controlled_workflow_jobs_and_failure_log(isolated, monkeypatch):
    app, owner, root, _, _, client = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    ci_transport(client, monkeypatch)
    app.state.github_account_transport = client.transport
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
    connection_id = root.split("/connections/v31/")[1].split("/")[0]
    target = {"connection_id": connection_id, **SELECTION}
    captured = {}
    script = [AIMessage(content="", tool_calls=[{"id": "ci-discover", "name": "discover_connector_reads", "args": {"connector_id": "github-account"}}])]
    for label, arguments in [
        ("runs", {**target, "kind": "runs"}),
        ("workflow", {**target, "kind": "file", "commit": "a" * 40, "path": ".github/workflows/ci.yml"}),
        ("jobs", {**target, "kind": "jobs", "run_id": 42, "commit": "a" * 40}),
        ("log", {**target, "kind": "job_log", "run_id": 42, "job_id": 43, "commit": "a" * 40}),
    ]:
        script.append(AIMessage(content="", tool_calls=[{"id": "ci-" + label, "name": "invoke_connector_read",
            "args": {"capability_id": CAPABILITY_ID, "arguments": arguments}}]))
    script.append(AIMessage(content="Controlled fixture diagnosis: run 42 at the pinned commit failed because requests was unavailable; review CI dependency installation."))
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: _capture(script, captured))
    response = owner.post(base + "/agent/run", json={"question": "Why did this repository's latest CI workflow fail?"})
    assert response.status_code == 200, response.text
    evidence = {key: captured["ci-" + key]["result"]["evidence"] for key in ["runs", "workflow", "jobs", "log"]}
    assert evidence["runs"]["items"][0]["conclusion"] == "failure"
    assert "pip install pytest" in evidence["workflow"]["text"]
    assert evidence["jobs"]["items"][0]["id"] == evidence["log"]["job_id"] == 43
    assert "No module named 'requests'" in evidence["log"]["text"]
    assert evidence["log"]["commit"] == evidence["workflow"]["commit"]
    assert "one-use-fixture" not in str(captured) and "p3-controlled-access" not in str(captured)


def test_revocation_after_agent_discovery_denies_stale_file_tool_before_provider(isolated, monkeypatch):
    _app, owner, root, _, calls, _ = connected(isolated, monkeypatch)
    _, _, _, _, base = isolated
    assert owner.post(root + "/repositories/select", json=SELECTION).status_code == 201
    assert owner.put(base + "/model", json={"provider": "local"}).status_code == 200
    connection_id = root.split("/connections/v31/")[1].split("/")[0]
    captured, revoked = {}, []

    def revoke_after_discovery(_messages, outputs):
        if "stale-discover" in outputs and not revoked:
            response = owner.post(root.removesuffix("/github") + "/revoke")
            assert response.status_code == 200
            revoked.append(len(calls))

    script = [
        AIMessage(content="", tool_calls=[{"id": "stale-discover", "name": "discover_connector_reads", "args": {"connector_id": "github-account"}}]),
        AIMessage(content="", tool_calls=[{"id": "stale-file", "name": "invoke_connector_read", "args": {
            "capability_id": CAPABILITY_ID, "arguments": {"kind": "file", "connection_id": connection_id,
                **SELECTION, "path": "app.py", "commit": "a" * 40}}}]),
    ]
    monkeypatch.setattr("foundation.agent_runtime.runtime.build_chat_model", lambda **_: _capture(script, captured, revoke_after_discovery))
    response = owner.post(base + "/agent/run", json={"question": "Inspect my permitted source file"})
    assert response.status_code == 200
    assert captured["stale-file"]["status"] == "blocked"
    assert revoked == [len(calls)]


def test_signed_downloads_do_not_reach_transport_logs_and_other_contexts_still_log(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _, _, client = provider()
    ci_transport(client, monkeypatch)
    result = client.job_log(9, 31, run_id=42, job_id=43, commit="a" * 40)
    with credential_http(), ThreadPoolExecutor(max_workers=1) as pool:
        logging.getLogger("httpcore.http11").debug("httpcore-sensitive-redirect")
        pool.submit(logging.getLogger("httpx").info, "concurrent-context-visible").result(timeout=2)
    logging.getLogger("httpx").info("unrelated-context-visible")
    assert result["job_id"] == 43
    assert "one-use-fixture" not in caplog.text and "controlled-p3-access" not in caplog.text
    assert "unrelated-context-visible" in caplog.text
    assert "concurrent-context-visible" in caplog.text and "httpcore-sensitive-redirect" not in caplog.text
