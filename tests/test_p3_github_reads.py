import base64
import hashlib
import json

import httpx
import pytest

from foundation.v3.github_account import GitHubAccountDenied, GitHubReadClient, GitHubReadUnavailable


def provider(token="controlled-p3-access"):
    state = {"user": 101, "app": 7, "suspended": None, "permissions": {
        "metadata": "read", "contents": "read", "pull_requests": "read", "actions": "read"},
        "repositories": [{"id": 31, "full_name": "fixture/repository", "default_branch": "main"}],
        "content": b"hello\n", "status": 200}
    calls = []

    def transport(request):
        assert request.method == "GET" and request.url.host == "api.github.com"
        assert request.headers["Authorization"] == "Bearer " + token
        calls.append(request)
        if state["status"] != 200:
            return httpx.Response(state["status"])
        if request.url.path == "/user":
            return httpx.Response(200, json={"id": state["user"]})
        if request.url.path == "/user/installations":
            return httpx.Response(200, json={"installations": [{"id": 9, "app_id": state["app"],
                "account": {"login": "fixture"}, "suspended_at": state["suspended"], "permissions": state["permissions"]}]})
        if request.url.path == "/user/installations/9/repositories":
            return httpx.Response(200, json={"repositories": state["repositories"]})
        assert request.url.path == "/repos/fixture/repository/contents/app.py"
        assert request.url.params["ref"] == "a" * 40
        content = state["content"]
        sha = "ce013625030ba8dba906f756967f9e9ca394464a" if content == b"hello\n" else hashlib.sha1(
            b"blob " + str(len(content)).encode() + b"\0" + content).hexdigest()
        return httpx.Response(200, json={"type": "file", "path": "app.py", "sha": sha, "encoding": "base64",
            "size": len(content), "content": base64.b64encode(content).decode()})

    return state, calls, GitHubReadClient(token, "101", 7, httpx.MockTransport(transport))


@pytest.mark.parametrize("change", ["identity", "app", "write", "suspended", "installation"])
def test_provider_intersection_denies_foreign_or_overprivileged_installations(change):
    state, calls, client = provider()
    if change == "identity":
        state["user"] = 102
    elif change == "app":
        state["app"] = 8
    elif change == "write":
        state["permissions"]["contents"] = "write"
    elif change == "suspended":
        state["suspended"] = "2026-12-13T00:00:00Z"
    with pytest.raises(GitHubAccountDenied):
        client.repositories(10 if change == "installation" else 9)
    assert not any("/repositories" in request.url.path for request in calls)


def test_pinned_file_has_independent_content_identity_and_current_resource_checks():
    state, calls, client = provider()
    selected = client.repositories(9)["repositories"][0]
    assert selected.repository_id == 31
    result = client.file(9, 31, path="app.py", commit="a" * 40)
    assert result["text"] == "hello\n" and result["blob_sha"] == "ce013625030ba8dba906f756967f9e9ca394464a"
    assert result["commit"] == "a" * 40 and result["untrusted_content"] is True
    state["repositories"] = []
    with pytest.raises(GitHubAccountDenied):
        client.file(9, 31, path="app.py", commit="a" * 40)
    assert sum("/contents/" in request.url.path for request in calls) == 1
    assert "controlled-p3-access" not in repr(client)


def test_secret_content_withheld_and_unsafe_paths_denied_before_provider_request():
    state, calls, client = provider()
    state["content"] = b"password = 'controlled-sensitive-value'"
    result = client.file(9, 31, path="app.py", commit="a" * 40)
    assert result["redacted"] and "controlled-sensitive-value" not in json.dumps(result)
    count = len(calls)
    for path in ("../app.py", ".env", "secrets/key.txt", "private.pem", "\\app.py"):
        with pytest.raises(GitHubAccountDenied):
            client.file(9, 31, path=path, commit="a" * 40)
    assert len(calls) == count


def test_rate_limits_are_not_misreported_as_revocation_and_request_fanout_is_bounded():
    state, _, client = provider()
    state["status"] = 429
    with pytest.raises(GitHubReadUnavailable):
        client.repositories(9)
    state["status"] = 200
    client.remaining_requests = 1
    with pytest.raises(GitHubAccountDenied, match="limit"):
        client.repositories(9)
