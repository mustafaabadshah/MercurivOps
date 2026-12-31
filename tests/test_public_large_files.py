"""Large files of a public repository are fetched directly and must match the commit exactly."""
import base64
import hashlib

import httpx
import pytest

from foundation.v3 import github_engineering as engineering


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(engineering.tempfile, "tempdir", str(tmp_path))
    return tmp_path / "mercurivops-public-files"


BIG = b"m" * (engineering.PUBLIC_DIRECT_BYTES + 1)
SMALL = b"print('hi')\n"


def _sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _client(private: bool, big_size: int = len(BIG)):
    client = object.__new__(engineering.LiveGitHubClient)
    client._repo_path = lambda *a, **k: ("token", "/repos/o/r", {"full_name": "o/r", "private": private})
    tree = [{"path": "app.py", "type": "blob", "mode": "100644", "sha": _sha(SMALL), "size": len(SMALL)},
            {"path": "model/model.h5", "type": "blob", "mode": "100644", "sha": _sha(BIG), "size": big_size}]
    blobs = {_sha(SMALL): SMALL, _sha(BIG): BIG}

    def request(method, endpoint, token):
        if "/git/trees/" in endpoint:
            return {"tree": tree}
        return {"encoding": "base64", "content": base64.b64encode(blobs[endpoint.rsplit("/", 1)[1]]).decode()}

    client._request = request
    return client


def _serve(monkeypatch, content: bytes, seen: list):
    real = engineering.fetch_public_blob

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=content)

    monkeypatch.setattr(engineering, "fetch_public_blob",
                        lambda *a: real(*a, transport=httpx.MockTransport(handler)))


def test_a_large_public_file_is_downloaded_without_any_sign_in(monkeypatch):
    seen: list = []
    _serve(monkeypatch, BIG, seen)
    files = _client(private=False).read_source_tree(1, 2, "abc123")
    assert files == {"app.py": SMALL, "model/model.h5": BIG}
    [request] = seen
    assert str(request.url) == "https://raw.githubusercontent.com/o/r/abc123/model/model.h5"
    assert "authorization" not in request.headers


def test_a_download_that_differs_from_the_commit_is_refused(monkeypatch):
    _serve(monkeypatch, BIG[:-1] + b"x", [])
    with pytest.raises(ValueError, match="does not match"):
        _client(private=False).read_source_tree(1, 2, "abc123")


def test_a_private_repository_is_never_downloaded_directly(monkeypatch):
    seen: list = []
    _serve(monkeypatch, BIG, seen)
    assert _client(private=True).read_source_tree(1, 2, "abc123")["model/model.h5"] == BIG
    with pytest.raises(ValueError, match="larger than"):
        _client(private=True, big_size=engineering.SOURCE_MAX_BYTES + 1).read_source_tree(1, 2, "abc123")
    assert seen == []


def test_a_large_file_is_kept_once_and_a_changed_copy_is_never_used(monkeypatch, own_folder):
    seen: list = []
    _serve(monkeypatch, BIG, seen)
    client = _client(private=False)
    for _ in range(2):
        assert client.read_source_tree(1, 2, "abc123")["model/model.h5"] == BIG
    assert len(seen) == 1  # seen live: 59 MB was downloaded again for every test run
    kept = own_folder / _sha(BIG)
    kept.write_bytes(BIG[:-1] + b"x")
    assert client.read_source_tree(1, 2, "abc123")["model/model.h5"] == BIG
    assert len(seen) == 2 and kept.read_bytes() == BIG
    monkeypatch.setattr(engineering, "KEPT_FILES_MAX_BYTES", 10)
    kept.unlink()
    client.read_source_tree(1, 2, "abc123")
    assert not list(own_folder.iterdir())
