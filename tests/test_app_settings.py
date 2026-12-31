"""A project's keys go in through one screen, reach only the app that runs, and are never shown or recorded."""
import json

import pytest

from foundation.app import seal
from foundation.execution import app_settings
from foundation.store import AuditEvent, Base, ProjectSetting, WorkspaceCustomServer, WorkspaceProviderKey
from tests.test_app_run import (  # noqa: F401
    _commit,
    _finish,
    _url,
    fake,
    world,
)

KEY = "sk-made-up-9f8e7d6c5b4a/+z"


def _settings(env, tail=""):
    return _url(env, "").removesuffix("/app-run") + "/settings" + tail


def _save(env, name="OPENAI_API_KEY", value=KEY):
    return env.client.post(_settings(env), json={"name": name, "value": value})


def _run(env, number):
    return _finish(env, env.client.post(_url(env, "/run"), json={"commit": _commit(env, number)}))


def test_a_key_reaches_the_app_and_nothing_else(world, fake):  # noqa: F811
    saved = _save(world, " openai_api_key ", KEY + "\n")
    assert saved.status_code == 200, saved.text
    assert [item["name"] for item in saved.json()["settings"]] == ["OPENAI_API_KEY"]
    assert KEY not in saved.text and KEY not in world.client.get(_settings(world)).text

    assert _run(world, 1)["state"] == "HEALTHY"

    assert fake.env == {"OPENAI_API_KEY": KEY}
    # Only the name is part of any command, so no process list, log or error can show the value.
    assert KEY not in json.dumps(fake.calls) and any("OPENAI_API_KEY" in call for call in fake.calls)
    with world.app.state.database() as db:
        for table in Base.metadata.sorted_tables:
            assert KEY not in repr(db.execute(table.select()).all()), table.name
        assert [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.setting.save")] == [
            "OPENAI_API_KEY added"]
        assert db.query(ProjectSetting).one().ciphertext != KEY


def test_one_click_gives_the_app_the_key_already_saved_for_the_model_server(world, fake):  # noqa: F811
    assert world.client.get(_settings(world)).json()["model_key"] is False
    assert world.client.post(_settings(world, "/use-model-key"), json={}).status_code == 409
    _save(world, "OPENAI_BASE_URL", "https://somewhere-else.example/v1")
    with world.app.state.database() as db:
        workspace = db.query(ProjectSetting).one().workspace_id
        db.add(WorkspaceCustomServer(workspace_id=workspace, base_url="https://models.example/v1", model="team/model",
                                     tools=True, checked_at=1))
        db.add(WorkspaceProviderKey(workspace_id=workspace, provider="custom", ciphertext=seal(KEY)))
        db.commit()
    given = world.client.post(_settings(world, "/use-model-key"), json={})
    assert given.status_code == 200 and given.json()["model_key"] is True and KEY not in given.text
    assert _run(world, 1)["state"] == "HEALTHY"
    # The key never goes with the other address that was saved before.
    assert fake.env == {"OPENAI_API_KEY": KEY, "OPENAI_BASE_URL": "https://models.example/v1", "OPENAI_MODEL": "team/model"}
    with world.app.state.database() as db:
        details = [row.detail for row in db.query(AuditEvent).filter(AuditEvent.action == "app.setting.save")]
        assert "OPENAI_API_KEY added from the workspace's model server" in details and KEY not in repr(details)


def test_the_apps_own_log_hides_the_key_it_started_with_even_after_it_was_replaced(world, fake):  # noqa: F811
    _save(world)
    _run(world, 1)
    _save(world, value="another-value-entirely")
    fake.exit_code = 1
    world.app.state.check_apps()
    seen = world.client.get(_url(world)).json()["incident"]["logs"]
    assert "cannot sign in with [hidden: OPENAI_API_KEY]" in seen and KEY not in seen


def test_an_app_with_keys_is_refused_where_the_keys_would_be_stored(world, fake):  # noqa: F811
    _save(world)
    commit = _commit(world, 1)
    for tool in ("terraform", "kubernetes"):
        refused = world.client.post(_url(world, f"/{tool}/plan"), json={"commit": commit})
        assert refused.status_code == 409 and "OPENAI_API_KEY" in refused.json()["detail"], refused.text
        assert KEY not in refused.text


def test_a_removed_key_is_gone_at_the_next_start(world, fake):  # noqa: F811
    _save(world)
    _run(world, 1)
    assert world.client.post(_settings(world, "/remove"), json={"name": "OPENAI_API_KEY"}).json()["settings"] == []
    _run(world, 2)
    assert fake.env == {}
    assert world.client.post(_settings(world, "/remove"), json={"name": "OPENAI_API_KEY"}).status_code == 404


def test_the_code_says_which_keys_are_missing(world, fake):  # noqa: F811
    commit = _commit(world, 3)
    world.harness.trees[commit]["bot.py"] = 'import os\nKEY = os.environ["OPENAI_API_KEY"]\n'
    assert world.client.get(_settings(world, "/needed")).json() == {"commit": commit, "missing": ["OPENAI_API_KEY"],
                                                                            "services": [], "worker": ""}
    _save(world)
    assert world.client.get(_settings(world, "/needed")).json()["missing"] == []


@pytest.mark.parametrize("name,value", [("PATH", "x" * 9), ("DOCKER_HOST", "x" * 9), ("1KEY", "x" * 9), ("A B", "x" * 9),
                                        ("GOOD_KEY", ""), ("GOOD_KEY", "secret-one\nsecret-two")])
def test_a_bad_name_or_value_is_refused_without_repeating_the_value(world, name, value):  # noqa: F811
    refused = _save(world, name, value)
    assert refused.status_code == 409
    assert not value or value.split("\n")[0] not in refused.text


def test_only_names_without_a_default_outside_tests_are_asked_for():
    files = {
        "app.py": b'os.environ["DATABASE_URL"]; os.getenv("API_TOKEN"); os.getenv("PORT"); os.getenv("A_KEY", "x")\n'
                  b'os.environ["SET_HERE"] = "1"\n',
        "web/a.ts": b'process.env.STRIPE_KEY; process.env.OTHER_KEY ?? "x"; process.env.NODE_ENV',
        "tests/test_app.py": b'os.environ["TEST_KEY"]', "README.md": b'os.environ["DOC_KEY"]'}
    assert app_settings.needed(files) == ["API_TOKEN", "DATABASE_URL", "STRIPE_KEY"]


def test_a_key_is_hidden_in_every_way_it_is_written():
    said = f"{KEY} https://x/?k=sk-made-up-9f8e7d6c5b4a%2F%2Bz ok"
    assert app_settings.hide(said, {"K": KEY, "N": "ok"}) == "[hidden: K] https://x/?k=[hidden: K] ok"
