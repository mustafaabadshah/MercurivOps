"""A web link opens only for typed addresses, never stays open when the app is visible, and leaves no address behind."""
import subprocess
import time

import httpx
import pytest

from foundation.execution.local_app import AppRunError
from foundation.execution.web_link import WebLinks
from foundation.store import AuditEvent
from tests.test_app_run import _commit, _finish, _url, fake, world  # noqa: F401

ADDRESS = "https://some-new-words.trycloudflare.com"


class Cloudflare:
    """Docker and the outside view of the link."""

    def __init__(self, seen=302, protected=True, sign_in="https://login.trycloudflare.com/authorize?hostname=x"):
        self.sign_in = sign_in
        self.seen, self.protected, self.commands, self.open, self.now = seen, protected, [], False, 1000.0

    def run(self, arguments, timeout):
        self.commands.append(arguments)
        out, code = "", 0
        if arguments[0] == "run":
            self.open = True
        elif arguments[0] == "rm":
            self.open = False
        elif arguments[0] == "logs":
            out = ("Your protected quick Tunnel has been created! " if self.protected else "Your quick Tunnel: ") + ADDRESS
        elif arguments[:2] == ["container", "inspect"]:
            code = 0 if self.open else 1
        return subprocess.CompletedProcess(arguments, code, out, "")

    def fetch(self, url, **_request):
        headers = {"location": self.sign_in} if self.seen == 302 else {}
        return httpx.Response(self.seen, headers=headers, request=httpx.Request("GET", url))

    def links(self):
        return WebLinks(run=self.run, fetch=self.fetch, wait=lambda _s: None, clock=lambda: self.now)


class App:
    name, id, running = "mercurivops-app-abc", "one", True

    def current(self):
        return {"id": self.id, "image": "i", "running": self.running}

    def failure(self, found):
        return "" if found["running"] else "stopped"

    def _image_port(self, _image):
        return 8080


def test_a_protected_link_reaches_only_its_app_and_ends_on_time():
    cloud, app = Cloudflare(), App()
    links = cloud.links()
    assert links.begin(app, ["A@example.com", "b@example.com"], 1)() == "open"
    [started] = [command for command in cloud.commands if command[0] == "run"]
    assert started[started.index("--network") + 1] == "container:mercurivops-app-abc"
    assert started[started.index("timeout") + 2] == "3600" and "--publish" not in started
    assert started[started.index("--allowed-mail") + 1] == "a@example.com,b@example.com"
    view = links.view(app)
    assert (view["state"], view["url"], view["people"]) == ("OPEN", ADDRESS, 2) and "example" not in str(view)
    with pytest.raises(AppRunError, match="already has a link"):
        links.begin(app, ["a@example.com"], 1)
    links.tidy(lambda _key: app)
    assert links.view(app)["state"] == "OPEN"
    cloud.now += 3600
    links.tidy(lambda _key: app)
    assert links.view(app)["state"] == "CLOSED" and not cloud.open


@pytest.mark.parametrize(("cloud", "why"), [
    (Cloudflare(seen=200), "without signing in"), (Cloudflare(seen=404), "without signing in"),
    (Cloudflare(sign_in="/login"), "without signing in"),  # the app's own page, not Cloudflare's
    (Cloudflare(protected=False), "did not confirm"), (Cloudflare(seen=530), "could not be checked")])
def test_a_link_that_is_not_proven_private_is_closed_at_once(cloud, why):
    links, app = cloud.links(), App()
    assert why in links.begin(app, ["a@example.com"], 4)()
    assert not cloud.open and links.view(app)["url"] == "" and why in links.view(app)["detail"]


@pytest.mark.parametrize("silent", [2, 99])
def test_a_link_service_that_does_not_answer_is_asked_again(silent):
    cloud, app = Cloudflare(), App()

    def run(arguments, timeout):
        done = cloud.run(arguments, timeout)
        starts = sum(command[0] == "run" for command in cloud.commands)
        if arguments[0] == "logs" and starts <= silent:  # the program ended, and its container is gone
            return subprocess.CompletedProcess(arguments, 1, "", "No such container")
        return done

    links = WebLinks(run=run, fetch=cloud.fetch, wait=lambda _s: None, clock=lambda: cloud.now)
    said = links.begin(app, ["a@example.com"], 1)()
    assert said == "open" if silent == 2 else "did not answer" in said and not cloud.open


def test_an_update_of_the_app_closes_its_link():
    cloud, app = Cloudflare(), App()
    links = cloud.links()
    links.begin(app, ["a@example.com"], 1)()
    app.id = "two"
    links.tidy(lambda _key: app)
    assert not cloud.open and "updated" in links.view(app)["detail"]


@pytest.mark.parametrize("emails", [[], ["*@example.com"], ["a"], ["a@example.com,b@example.com"], ["a@b.co"] * 1 + ["x y@b.co"]])
def test_only_full_addresses_are_accepted(emails):
    with pytest.raises(AppRunError):
        Cloudflare().links().begin(App(), emails, 1)


def test_the_owner_opens_and_closes_it_and_no_address_is_recorded(world, fake):  # noqa: F811
    cloud = Cloudflare()
    world.app.state.web_links.__init__(run=cloud.run, fetch=cloud.fetch, wait=lambda _s: None)
    url = _url(world, "").removesuffix("/app-run") + "/web-link"
    ask = {"emails": ["mate@example.com"], "hours": 1}
    assert world.client.post(url, json=ask).status_code == 409  # nothing runs
    _finish(world, world.client.post(_url(world, "/run"), json={"commit": _commit(world, 1)}))
    assert world.client.post(url, json=ask).status_code == 202
    deadline = time.monotonic() + 20
    while world.client.get(url).json()["state"] != "OPEN" and time.monotonic() < deadline:
        time.sleep(0.1)
    assert world.client.get(url).json()["url"] == ADDRESS
    assert world.client.post(url + "/close").json()["state"] == "CLOSED" and not cloud.open
    with world.app.state.database() as db:
        said = [(row.action, row.detail) for row in db.query(AuditEvent).filter(AuditEvent.action.like("app.link.%"))]
    assert ("app.link.approve", "1 person, 1 hours") in said and "mate" not in str(said)
