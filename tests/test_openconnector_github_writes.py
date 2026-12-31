"""Governed GitHub writes and CI reads through Open Connector, against a fake transport.

Fixture checks only: the fake models the documented proxy envelope, not a live service.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import foundation.app as app_module
from foundation.integrations.broker import OpenConnectorBroker, UnsupportedBrokerCapabilityError
from foundation.store import Member, ProjectSourceRecord, Repository
from foundation.trusted_principal import controlled_verified_human_principal
from foundation.v3.github_engineering import issue_github_approval, prepare_github_change_proposal
from foundation.v3.github_mutation_gateway import (
    issue_github_mutation_authorization,
    revoke_github_approval,
)

BASE_SHA = "a" * 40
REPO_ID = 5001
INSTALL_ID = 9001
REPO = "sandbox/example-api"
USER = "ws_1:user_1"
AUTH_CONFIG = "ac_github_app"
ENV = {
    "INTEGRATION_PROVIDER": "openconnector",
    "OPEN_CONNECTOR_BASE_URL": "https://api.openconnector.dev",
    "OPEN_CONNECTOR_PROJECT_KEY": "oc_fake_key",
    "OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID": AUTH_CONFIG,
}
OPERATIONS = ["github.branch.create", "github.commit.create", "github.pull.create"]


class FakeOpenConnector:
    """Open Connector connection routes plus a tiny GitHub behind the proxy."""

    def __init__(self) -> None:
        self.connection = {
            "id": "conn_1", "toolkitSlug": "github", "userId": USER,
            "status": "active", "disabled": False, "authConfigId": AUTH_CONFIG,
            "authMethodId": "github.app",
        }
        self.repo_name = REPO
        self.refs = {"main": BASE_SHA}
        self.commits = {BASE_SHA: {"app.py": "app = 1\n"}}
        self.blobs: dict[str, str] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.pulls: dict[int, dict] = {}
        self.check_runs: list[dict] = []
        self.statuses: list[dict] = []
        self.writes: list[str] = []
        self.lose_response_for: str | None = None
        self.installations_status = 200
        self.permissions: dict[str, str] = {}
        self.log: list[str] = []
        self.revoke_after: str | None = None
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "oc_fake_key"
        path = request.url.path
        self.log.append("check" if not path.endswith("/proxy") else "{method} {endpoint}".format(**json.loads(request.content)))
        if path == "/api/v1/connections":
            return httpx.Response(200, json={"items": [self.connection], "total": 1})
        if path == "/api/v1/connections/conn_1":
            return httpx.Response(200, json=self.connection)
        assert path == "/api/v1/connections/conn_1/proxy"
        sent = json.loads(request.content)
        assert sent["userId"] == USER
        method, endpoint = sent["method"], unquote(sent["endpoint"])
        status, data = self.github(method, endpoint, sent.get("query") or {}, sent.get("body"))
        if method != "GET":
            self.writes.append(f"{method} {endpoint}")
            if self.revoke_after and endpoint.endswith(self.revoke_after):
                self.connection["status"] = "revoked"
            if self.lose_response_for and endpoint.endswith(self.lose_response_for):
                raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"status": status, "headers": {}, "data": data})

    def github(self, method, endpoint, query, body):
        if endpoint.startswith("/user/installations"):
            if self.installations_status != 200:
                return self.installations_status, {}
            if endpoint == "/user/installations":
                return 200, {"installations": [{"id": INSTALL_ID, "app_slug": "example-app", "permissions": self.permissions}]}
            assert endpoint == f"/user/installations/{INSTALL_ID}/repositories"
            return 200, {"repositories": [{"id": REPO_ID, "full_name": self.repo_name, "default_branch": "main"}]}
        repo = f"/repos/{self.repo_name}"
        if endpoint == f"/repositories/{REPO_ID}":
            return 200, {"id": REPO_ID, "full_name": self.repo_name, "default_branch": "main"}
        assert endpoint.startswith(repo + "/"), endpoint
        tail = endpoint[len(repo) + 1:]
        if tail == "commits/main":
            return 200, {"sha": self.refs["main"]}
        if tail == "branches":
            return 200, [{"name": n, "commit": {"sha": s}} for n, s in self.refs.items()]
        if tail.startswith("git/ref/heads/"):
            sha = self.refs.get(tail.removeprefix("git/ref/heads/"))
            return (200, {"object": {"sha": sha}}) if sha else (404, {})
        if tail == "git/refs" and method == "POST":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return 201, {"ref": body["ref"]}
        if tail.startswith("git/commits/") and method == "GET":
            return 200, {"tree": {"sha": "tree_" + tail.rsplit("/", 1)[-1]}}
        if tail == "git/blobs":
            sha = f"blob{len(self.blobs)}"
            self.blobs[sha] = base64.b64decode(body["content"]).decode()
            return 201, {"sha": sha}
        if tail.startswith("git/trees/") and method == "GET":
            return 200, {"tree": [{"path": p, "type": "blob", "size": len(c), "sha": "sha-" + p}
                                  for p, c in self.commits[tail.rsplit("/", 1)[-1]].items()]}
        if tail == "git/trees":
            files = dict(self.commits[body["base_tree"].removeprefix("tree_")])
            files.update({e["path"]: self.blobs[e["sha"]] for e in body["tree"]})
            self.trees["newtree"] = files
            return 201, {"sha": "newtree"}
        if tail == "git/commits":
            self.commits["c" * 40] = self.trees[body["tree"]]
            return 201, {"sha": "c" * 40}
        if tail.startswith("git/refs/heads/") and method == "PATCH":
            assert body["force"] is False
            self.refs[tail.removeprefix("git/refs/heads/")] = body["sha"]
            return 200, {}
        if tail.startswith("contents/"):
            content = self.commits[query["ref"]].get(tail.removeprefix("contents/"))
            if content is None:
                return 404, {}
            return 200, {"encoding": "base64", "content": base64.b64encode(content.encode()).decode()}
        if tail == "pulls" and method == "POST":
            self.pulls[1] = {
                "number": 1, "title": body["title"], "state": "open", "html_url": f"https://github.com/{REPO}/pull/1",
                "head": {"ref": body["head"], "sha": self.refs[body["head"]]}, "base": {"ref": body["base"]},
            }
            return 201, self.pulls[1]
        if tail == "pulls":
            return 200, list(self.pulls.values())
        if tail == "pulls/1":
            return 200, self.pulls[1]
        if tail == "pulls/1/files":
            head = self.commits[self.pulls[1]["head"]["sha"]]
            return 200, [{"filename": p, "status": "added"} for p, c in head.items() if self.commits[BASE_SHA].get(p) != c]
        if tail.endswith("/check-runs"):
            return 200, {"total_count": len(self.check_runs), "check_runs": self.check_runs}
        if tail.endswith("/status"):
            sha = tail.split("/")[1]
            return 200, {"sha": sha, "total_count": len(self.statuses), "statuses": self.statuses}
        raise AssertionError(f"unexpected {method} {endpoint}")


def _engine(fake: FakeOpenConnector, *, user_id: str = USER, env: dict[str, str] = ENV):
    broker = OpenConnectorBroker(environ=env, transport=fake.transport)
    return broker.github_engine(user_id=user_id, repository_id=REPO_ID, full_name=REPO, installation_id=INSTALL_ID)


def _approved(engine, *, operations=OPERATIONS, repository_id: int = REPO_ID):
    proposal = prepare_github_change_proposal(
        workspace_id="ws_1", project_id="proj_1", repository_id=repository_id, repository_name=REPO,
        installation_id=INSTALL_ID, base_branch="main", base_commit=BASE_SHA,
        target_branch="mercurivops/change", proposed_files={"docs/note.md": "hello\n"}, provider=engine.provider,
    )
    return proposal, issue_github_approval(
        proposal, actor_id="user_1", actor_role="owner", approved_operations=operations
    )


def _lease(engine, proposal, approval, operation: str):
    return issue_github_mutation_authorization(
        engine,
        principal=controlled_verified_human_principal(
            user_id="user_1", workspace_id="ws_1", project_id="proj_1", role="owner"
        ),
        proposal=proposal, approval=approval, operation_type=operation,
    )


def _branch(engine, proposal, approval):
    return engine.create_branch(
        proposal=proposal, approval=approval, operation_id="op:branch",
        mutation_authorization=_lease(engine, proposal, approval, "github.branch.create"),
    )


def _commit(engine, proposal, approval):
    return engine.create_commit(
        proposal=proposal, approval=approval, operation_id="op:commit", commit_message="add note",
        mutation_authorization=_lease(engine, proposal, approval, "github.commit.create"),
    )


def _pull(engine, proposal, approval):
    return engine.create_pull(
        proposal=proposal, approval=approval, operation_id="op:pull", title="Note", body="Note",
        mutation_authorization=_lease(engine, proposal, approval, "github.pull.create"),
    )


def test_approved_branch_commit_and_pull_record_verified_receipts() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)

    assert _branch(engine, proposal, approval).verified
    assert _commit(engine, proposal, approval).verified
    pull = _pull(engine, proposal, approval)

    assert pull.verified and pull.head_sha == "c" * 40
    assert [r.state for r in engine.receipts.values()] == ["SUCCEEDED"] * 3
    assert {r.approval_digest for r in engine.receipts.values()} == {approval.approval_digest}
    assert {r.base_revision for r in engine.receipts.values()} == {BASE_SHA}
    assert f"POST /repos/{REPO}/pulls" in fake.writes


def test_lost_pull_response_is_reconciled_by_reading() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    _branch(engine, proposal, approval)
    _commit(engine, proposal, approval)
    fake.lose_response_for = "/pulls"

    assert _pull(engine, proposal, approval).verified
    assert fake.writes.count(f"POST /repos/{REPO}/pulls") == 1


def test_no_approval_means_no_write() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)

    with pytest.raises(PermissionError, match="Explicit approval required"):
        engine.create_branch(proposal=proposal, approval=None, operation_id="op:branch")
    with pytest.raises(PermissionError, match="gateway authorization"):
        engine.create_branch(proposal=proposal, approval=approval, operation_id="op:branch")
    provider = engine.provider
    with pytest.raises(PermissionError, match="No approved proposal"):
        provider.create_branch(INSTALL_ID, REPO_ID, proposal.target_branch, BASE_SHA)
    with pytest.raises(PermissionError, match="No approved proposal"):
        provider.create_commit(INSTALL_ID, REPO_ID, proposal.target_branch, BASE_SHA, {"a.py": ""}, "m")
    with pytest.raises(PermissionError, match="No approved proposal"):
        provider.create_pull(INSTALL_ID, REPO_ID, proposal.target_branch, "main", "t", "b")
    assert fake.writes == []


def test_revoked_approval_means_no_write() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    revoke_github_approval(approval)

    with pytest.raises(PermissionError, match="revoked"):
        _branch(engine, proposal, approval)
    assert fake.writes == []


def test_wrong_repository_is_denied() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)

    with pytest.raises(PermissionError, match="outside this Open Connector grant"):
        engine.provider.get_repo(INSTALL_ID, REPO_ID + 1)
    # The repository behind the granted ID is no longer the one that was approved.
    fake.repo_name = "someone/else"
    with pytest.raises(PermissionError, match="different repository"):
        _branch(engine, proposal, approval)
    assert fake.writes == []


def test_authorized_write_cannot_be_redirected() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    engine.provider.bind_authorized_mutation("github.branch.create", proposal, approval)

    with pytest.raises(PermissionError, match="approved repository and branch"):
        engine.provider.create_branch(INSTALL_ID, REPO_ID, "main", BASE_SHA)
    assert fake.writes == []


@pytest.mark.parametrize("step", ["branch", "commit", "pull"])
def test_stale_base_sha_is_denied(step: str) -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    if step != "branch":
        _branch(engine, proposal, approval)
    if step == "pull":
        _commit(engine, proposal, approval)
    before = list(fake.writes)
    fake.refs["main"] = "b" * 40

    action = {"branch": _branch, "commit": _commit, "pull": _pull}[step]
    with pytest.raises(ValueError, match="Base commit changed"):
        action(engine, proposal, approval)
    assert fake.writes == before


@pytest.mark.parametrize(
    "change",
    [{"status": "revoked"}, {"disabled": True}, {"userId": "ws_1:other"}, {"authConfigId": "ac_personal_token"},
     {"authMethodId": "github.oauth2"}],
)
def test_unusable_connection_is_denied_before_and_after_resolution(change: dict) -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    fake.connection.update(change)

    with pytest.raises(PermissionError):
        _branch(engine, proposal, approval)
    with pytest.raises(PermissionError):
        _engine(fake)
    assert fake.writes == []


def test_oauth_sign_in_with_a_github_app_client_is_accepted() -> None:
    fake = FakeOpenConnector()
    fake.connection.update({"authMethodId": "github.oauth2", "grantedScopes": []})
    engine = _engine(fake)
    proposal, approval = _approved(engine)

    _branch(engine, proposal, approval)

    assert fake.writes == ["POST /repos/" + REPO + "/git/refs"]


@pytest.mark.parametrize(
    "scopes, installations_status",
    [(["read:user", "repo"], 200), (None, 200), ([], 403)],
)
def test_oauth_sign_in_without_github_app_proof_is_denied(scopes, installations_status: int) -> None:
    fake = FakeOpenConnector()
    fake.connection.update({"authMethodId": "github.oauth2", "grantedScopes": scopes})
    fake.installations_status = installations_status

    with pytest.raises(PermissionError):
        _engine(fake)
    assert fake.writes == []


def test_missing_auth_config_setting_fails_closed() -> None:
    env = {k: v for k, v in ENV.items() if k != "OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID"}
    with pytest.raises(PermissionError, match="AUTH_CONFIG_ID"):
        _engine(FakeOpenConnector(), env=env)


def _ci(fake: FakeOpenConnector) -> dict:
    return OpenConnectorBroker(environ=ENV, transport=fake.transport).read_github_ci_status(
        user_id=USER, repository_id=REPO_ID, full_name=REPO, installation_id=INSTALL_ID, head_sha=BASE_SHA
    )


def _run(conclusion: str | None, *, sha: str = BASE_SHA) -> dict:
    return {"name": "ci", "head_sha": sha, "status": "completed" if conclusion else "in_progress", "conclusion": conclusion}


def test_ci_status_is_for_the_exact_head_sha_and_never_assumes_success() -> None:
    fake = FakeOpenConnector()
    assert _ci(fake)["state"] == "none"
    fake.check_runs = [_run(None)]
    assert _ci(fake)["state"] == "pending"
    fake.check_runs = [_run("success")]
    assert _ci(fake)["state"] == "success"
    fake.statuses = [{"context": "legacy", "state": "error"}]
    assert _ci(fake)["state"] == "failure"
    fake.statuses = []
    fake.check_runs = [_run("success", sha="d" * 40)]
    with pytest.raises(RuntimeError, match="different commit"):
        _ci(fake)


def test_ci_status_requires_a_full_sha() -> None:
    engine = _engine(FakeOpenConnector())
    with pytest.raises(ValueError, match="40-character"):
        engine.provider.ci_status(INSTALL_ID, REPO_ID, "main")


def test_unsupported_operations_raise() -> None:
    provider = _engine(FakeOpenConnector()).provider
    for call in (
        lambda: provider.read_logs(INSTALL_ID, REPO_ID, 1),
        lambda: provider.dispatch_workflow(INSTALL_ID, REPO_ID, "1", "main", {}),
        lambda: provider.rerun_workflow(INSTALL_ID, REPO_ID, 1),
        lambda: provider.cancel_workflow(INSTALL_ID, REPO_ID, 1),
    ):
        with pytest.raises(UnsupportedBrokerCapabilityError):
            call()


def test_api_propose_approve_execute_uses_only_open_connector(tmp_path: Path, monkeypatch) -> None:
    fake = FakeOpenConnector()
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(
        app_module, "active_integration_broker",
        lambda: OpenConnectorBroker(environ=ENV, transport=fake.transport),
    )
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'oc.db'}")
    client = TestClient(app)
    registered = client.post(
        "/auth/register", headers={"Origin": app_module.ORIGIN},
        json={"email": "owner@example.com", "password": "Password123!"},
    )
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": registered.cookies.get("mercurivops_csrf", "")}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "OC"}).json()["id"]
    project_id = client.post(
        f"/workspaces/{ws_id}/projects/onboard-url", headers=headers,
        json={"url": "https://github.com/fixture/runtime-manifest"},
    ).json()["project_id"]
    with app.state.database() as db:
        member = db.scalar(select(Member).where(Member.workspace_id == ws_id))
        source = db.scalar(select(ProjectSourceRecord).where(ProjectSourceRecord.project_id == project_id))
        fake.repo_name = source.label
        fake.connection["userId"] = f"{ws_id}:{member.user_id}"
        monkeypatch.setitem(globals(), "USER", f"{ws_id}:{member.user_id}")
    registered_repo = client.post(
        f"/workspaces/{ws_id}/integrations/openconnector/github/repositories",
        headers=headers, json={"full_name": fake.repo_name},
    )
    assert registered_repo.status_code == 201, registered_repo.text
    assert registered_repo.json()["commit"] == BASE_SHA
    base = f"/workspaces/{ws_id}/projects/{project_id}/github/proposals"

    created = client.post(
        base, headers=headers,
        json={"target_branch": "mercurivops/change", "proposed_files": {"docs/note.md": "hello\n"}},
    )
    assert created.status_code == 200, created.text
    proposal_id = created.json()["proposal_id"]
    execute = {"operation_id": "op-api-1", "commit_message": "add note", "pr_title": "Note", "pr_body": "Note"}
    unapproved = client.post(f"{base}/{proposal_id}/execute", headers=headers, json=execute)
    assert unapproved.status_code == 409 and fake.writes == []
    approved = client.post(
        f"{base}/{proposal_id}/approve", headers=headers, json={"approved_operations": OPERATIONS}
    )
    assert approved.status_code == 200, approved.text

    fake.connection["status"] = "revoked"
    denied = client.post(f"{base}/{proposal_id}/execute", headers=headers, json=execute)
    assert denied.status_code == 403 and fake.writes == []
    fake.connection["status"] = "active"

    created = client.post(
        base, headers=headers,
        json={"target_branch": "mercurivops/change-2", "proposed_files": {"docs/note.md": "hello\n"}},
    )
    proposal_id = created.json()["proposal_id"]
    client.post(f"{base}/{proposal_id}/approve", headers=headers, json={"approved_operations": OPERATIONS})
    done = client.post(
        f"{base}/{proposal_id}/execute", headers=headers, json={**execute, "operation_id": "op-api-2"}
    )
    assert done.status_code == 200, done.text
    assert done.json()["pull"]["verified"] is True
    assert [o["state"] for o in client.get(base).json()["operations"]] == ["SUCCEEDED"] * 3


def test_repository_registration_verifies_installation_and_owner(tmp_path: Path, monkeypatch) -> None:
    fake = FakeOpenConnector()
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(
        app_module, "active_integration_broker",
        lambda: OpenConnectorBroker(environ=ENV, transport=fake.transport),
    )
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'reg.db'}")
    client = TestClient(app)
    registered = client.post(
        "/auth/register", headers={"Origin": app_module.ORIGIN},
        json={"email": "owner@example.com", "password": "Password123!"},
    )
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": registered.cookies.get("mercurivops_csrf", "")}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "OC"}).json()["id"]
    url = f"/workspaces/{ws_id}/integrations/openconnector/github/repositories"
    with app.state.database() as db:
        user_id = f"{ws_id}:{db.scalar(select(Member).where(Member.workspace_id == ws_id)).user_id}"
    fake.connection["userId"] = user_id
    monkeypatch.setitem(globals(), "USER", user_id)

    def register(full_name: str = REPO) -> int:
        return client.post(url, headers=headers, json={"full_name": full_name}).status_code

    def rows() -> list[Repository]:
        with app.state.database() as db:
            return list(db.scalars(select(Repository).where(Repository.workspace_id == ws_id)))

    assert register("not-a-repository") == 400
    assert register("sandbox/..") == 400
    assert register("sandbox/not-installed") == 404
    fake.connection["status"] = "revoked"
    assert register() == 403
    fake.connection["status"] = "active"
    fake.installations_status = 403  # a sign-in that is not a GitHub App
    assert register() == 403
    fake.installations_status = 200
    assert rows() == []

    assert register() == 201
    first = rows()[0]
    assert (first.github_id, first.installation_id, first.commit) == (REPO_ID, INSTALL_ID, BASE_SHA)
    fake.refs["main"] = "b" * 40
    assert register() == 201
    refreshed = rows()
    assert len(refreshed) == 1 and refreshed[0].commit == "b" * 40
    assert refreshed[0].head_epoch == first.head_epoch + 1 and refreshed[0].needs_index
    assert fake.writes == []


@pytest.mark.parametrize("configured, expected", [("ac_mine", 200), ("", 409), ("ac_gone", 409)])
def test_connect_link_uses_the_configured_auth_config_among_several(
    tmp_path: Path, monkeypatch, configured: str, expected: int
) -> None:
    import foundation.integrations.openconnector_adapter as adapter

    for key, value in ENV.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("OPEN_CONNECTOR_GITHUB_AUTH_CONFIG_ID", configured)
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    used: list[str] = []
    monkeypatch.setattr(adapter, "list_openconnector_auth_configs", lambda **_: {
        "ok": True, "items": [{"id": "ac_old", "auth_method_id": "github.oauth2"}, {"id": "ac_mine"}],
    })
    monkeypatch.setattr(
        adapter, "create_openconnector_connect_link",
        lambda **kwargs: used.append(kwargs["auth_config_id"]) or {"ok": True},
    )
    client = TestClient(app_module.create_app(database_url=f"sqlite:///{tmp_path / 'link.db'}"))
    registered = client.post(
        "/auth/register", headers={"Origin": app_module.ORIGIN},
        json={"email": "owner@example.com", "password": "Password123!"},
    )
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": registered.cookies.get("mercurivops_csrf", "")}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "OC"}).json()["id"]

    response = client.post(f"/workspaces/{ws_id}/integrations/openconnector/github/connect-link", headers=headers)

    assert response.status_code == expected, response.text
    assert used == (["ac_mine"] if expected == 200 else [])


def test_every_write_is_preceded_by_a_fresh_connection_check_without_repeating_it_for_reads() -> None:
    fake = FakeOpenConnector()
    fake.connection.update({"authMethodId": "github.oauth2", "grantedScopes": []})
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    fake.log.clear()

    _branch(engine, proposal, approval)
    _commit(engine, proposal, approval)
    _pull(engine, proposal, approval)

    writes = [index for index, entry in enumerate(fake.log) if not entry.startswith(("check", "GET"))]
    assert len(writes) == len(fake.writes) == 6
    assert all(fake.log[index - 1] == "check" for index in writes)
    # The proof that this is a GitHub App sign-in is renewed for each of the three approved writes.
    assert fake.log.count("GET /user/installations") == 3
    assert len(fake.log) <= 40, fake.log


def test_access_revoked_halfway_through_a_commit_stops_before_the_branch_moves() -> None:
    fake = FakeOpenConnector()
    engine = _engine(fake)
    proposal, approval = _approved(engine)
    _branch(engine, proposal, approval)
    fake.revoke_after = "/git/blobs"

    with pytest.raises(PermissionError):
        _commit(engine, proposal, approval)
    assert fake.refs[proposal.target_branch] == BASE_SHA
    assert fake.writes[-1].endswith("/git/blobs")


def test_owner_connects_and_refreshes_a_repository_as_a_project(tmp_path: Path, monkeypatch) -> None:
    fake = FakeOpenConnector()
    fake.commits[BASE_SHA] = {"app.py": "app = 1\n", "README.md": "# Example\n", "settings.py": 'password = "hunter2hunter2"\n'}
    fake.commits["b" * 40] = {"app.py": "app = 2\n"}
    monkeypatch.setenv("MERCURIVOPS_LOCAL_VAULT_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(
        app_module, "active_integration_broker",
        lambda: OpenConnectorBroker(environ=ENV, transport=fake.transport),
    )
    app = app_module.create_app(database_url=f"sqlite:///{tmp_path / 'connect.db'}")
    client = TestClient(app)
    registered = client.post(
        "/auth/register", headers={"Origin": app_module.ORIGIN},
        json={"email": "owner@example.com", "password": "Password123!"},
    )
    headers = {"Origin": app_module.ORIGIN, "x-csrf-token": registered.cookies.get("mercurivops_csrf", "")}
    ws_id = client.post("/workspaces", headers=headers, json={"name": "OC"}).json()["id"]
    base = f"/workspaces/{ws_id}/integrations/openconnector/github"
    with app.state.database() as db:
        user_id = f"{ws_id}:{db.scalar(select(Member).where(Member.workspace_id == ws_id)).user_id}"
    signed_out = client.get(f"{base}/app-repositories").json()  # no sign-in for this user yet
    assert signed_out["signed_in"] is False and signed_out["repositories"] == []
    fake.connection["userId"] = user_id
    monkeypatch.setitem(globals(), "USER", user_id)

    def listed() -> list[dict]:
        return client.get(f"{base}/app-repositories").json()["repositories"]

    def connect(name: str = REPO):
        return client.post(f"{base}/projects", headers=headers, json={"full_name": name})

    assert client.get(f"{base}/app-repositories").json()["access_url"] == (
        "https://github.com/apps/example-app/installations/new")
    assert listed() == [{"github_id": REPO_ID, "name": REPO, "private": False, "project_id": None}]
    assert connect("sandbox/not-installed").status_code == 404
    first = connect()
    assert first.status_code == 201, first.text
    project_id = first.json()["project_id"]
    assert listed()[0]["project_id"] == project_id

    def source() -> tuple[str, dict[str, str]]:
        with app.state.database() as db:
            [row] = db.scalars(select(ProjectSourceRecord).where(ProjectSourceRecord.project_id == project_id))
            return row.commit_sha, {item["path"]: item["text"] for item in json.loads(row.snapshot_json)}

    # The file holding a credential is left out.
    assert source() == (BASE_SHA, {"app.py": "app = 1\n", "README.md": "# Example\n"})
    fake.refs["main"] = "b" * 40
    assert connect().json()["project_id"] == project_id
    assert source() == ("b" * 40, {"app.py": "app = 2\n"})
    with app.state.database() as db:
        db.scalar(select(Member).where(Member.workspace_id == ws_id)).role = "viewer"
        db.commit()
    assert client.get(f"{base}/app-repositories").status_code in {403, 404}
    assert connect().status_code in {403, 404}
    assert fake.writes == []


@pytest.mark.parametrize("stamps, chosen", [(("2026-01-02", "2026-01-01"), "conn_1"), (("2026-01-01", "2026-01-02"), "conn_2")])
def test_signing_in_again_uses_the_newest_sign_in(stamps: tuple[str, str], chosen: str) -> None:
    fake = FakeOpenConnector()
    rows = [{**fake.connection, "id": f"conn_{index + 1}", "createdAt": stamp} for index, stamp in enumerate(stamps)]
    original = fake.handle

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/connections":
            return httpx.Response(200, json={"items": rows, "total": 2})
        for row in rows:
            if request.url.path == f"/api/v1/connections/{row['id']}":
                return httpx.Response(200, json=row)
        return original(request)

    broker = OpenConnectorBroker(environ=ENV, transport=httpx.MockTransport(handle))
    assert broker._github_app_connection_id(USER) == chosen


def test_one_look_gives_the_newest_commit_and_the_open_pull_requests(monkeypatch) -> None:
    fake = FakeOpenConnector()
    others = fake.github
    monkeypatch.setattr(fake, "github", lambda method, endpoint, query, body: (
        (200, {"sha": fake.refs["main"]}) if endpoint.endswith("/commits/HEAD")
        else (200, [{"number": 7, "title": "Add a page", "created_at": "2026-12-31T10:00:00Z"}])
        if endpoint.endswith("/pulls") and method == "GET" and query["state"] == "open" else others(method, endpoint, query, body)))
    broker = OpenConnectorBroker(environ=ENV, transport=fake.transport)
    assert broker.repository_now(user_id=USER, full_name=fake.repo_name) == {
        "commit": fake.refs["main"], "pulls": [{"number": 7, "title": "Add a page", "opened": "2026-12-31"}]}
    fake.refs["main"] = "not a commit"
    with pytest.raises(RuntimeError):
        broker.repository_now(user_id=USER, full_name=fake.repo_name)


@pytest.mark.parametrize("granted", [False, True])
def test_workflow_changes_need_the_workflows_permission_before_anything_is_written(granted: bool) -> None:
    fake = FakeOpenConnector()
    if granted:
        fake.permissions = {"workflows": "write"}
    engine = _engine(fake)
    proposal = prepare_github_change_proposal(
        workspace_id="ws_1", project_id="proj_1", repository_id=REPO_ID, repository_name=REPO,
        installation_id=INSTALL_ID, base_branch="main", base_commit=BASE_SHA, target_branch="mercurivops/change",
        proposed_files={".github/workflows/ci.yml": "name: CI\n"}, provider=engine.provider,
    )
    approval = issue_github_approval(proposal, actor_id="user_1", actor_role="owner", approved_operations=OPERATIONS)

    if granted:
        assert _branch(engine, proposal, approval).verified
    else:
        with pytest.raises(PermissionError, match="not allowed to change workflow files"):
            _branch(engine, proposal, approval)
        assert fake.writes == []


def test_a_file_that_did_not_change_is_not_read_again(monkeypatch):
    import base64

    from foundation.integrations.broker import OpenConnectorBroker

    asked = []

    def read(_self, _connection, _user, endpoint, query=None):
        asked.append(endpoint)
        if "/git/trees/" in endpoint:
            return {"tree": [{"type": "blob", "path": "app.py", "sha": "a1", "size": 5},
                             {"type": "blob", "path": "tests/test_app.py", "sha": "t2", "size": 5}]}
        return {"encoding": "base64", "content": base64.b64encode(b"new").decode()}

    monkeypatch.setattr(OpenConnectorBroker, "_github_app_connection_id", lambda *_a: "c")
    monkeypatch.setattr(OpenConnectorBroker, "_github_read", read)
    known = [{"path": "app.py", "blob": "a1", "text": "kept"}, {"path": "tests/test_app.py", "blob": "t1", "text": "old"}]
    found = OpenConnectorBroker().read_repository_documents(user_id="u", full_name="team/app", commit="c" * 40, known=known)
    assert {item["path"]: item["text"] for item in found} == {"app.py": "kept", "tests/test_app.py": "new"}
    assert [path for path in asked if "/contents/" in path] == ["/repos/team/app/contents/tests/test_app.py"]
