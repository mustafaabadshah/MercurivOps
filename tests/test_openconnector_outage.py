"""A short Open Connector outage: reads are tried once more, writes never, and the screen gets a plain answer."""
import httpx
import pytest
from test_chat_plan_approval import world  # noqa: F401 - pytest fixture

from foundation.integrations.openconnector_adapter import ConnectorUnavailable, openconnector_github_proxy

ENV = {"INTEGRATION_PROVIDER": "openconnector", "OPEN_CONNECTOR_BASE_URL": "https://broker.example.test",
       "OPEN_CONNECTOR_PROJECT_KEY": "test-project-key"}


def _proxy(method, *answers):
    calls = []

    def handle(request):
        calls.append(request)
        answer = answers[min(len(calls), len(answers)) - 1]
        if answer is None:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(answer, json={"status": 200, "data": {"ok": True}})

    def send():
        return openconnector_github_proxy(connection_id="conn_1", user_id="u", method=method, endpoint="/user",
                                          environ=ENV, transport=httpx.MockTransport(handle))

    return send, calls


@pytest.mark.parametrize("first", [502, 408, None])
def test_a_read_is_tried_once_more(first):
    send, calls = _proxy("GET", first, 200)
    assert send() == (200, {"ok": True}) and len(calls) == 2


def test_a_read_that_keeps_failing_says_the_service_is_unavailable():
    send, calls = _proxy("GET", 502)
    with pytest.raises(ConnectorUnavailable, match="HTTP 502"):
        send()
    assert len(calls) == 2


@pytest.mark.parametrize("first", [502, None])
def test_a_write_is_never_sent_twice(first):
    send, calls = _proxy("POST", first, 200)
    with pytest.raises(TimeoutError):
        send()
    assert len(calls) == 1


def test_the_screen_gets_a_readable_answer_not_a_broken_request(world):  # noqa: F811
    class Down:
        @property
        def revoked(self):
            raise ConnectorUnavailable("Open Connector proxy returned HTTP 502.")

    world.app.state.github_harness = Down()
    answer = world.client.get(f"/api/v1/workspaces/{world.wid}/projects/p/app-run/preview",
                              headers={"origin": "http://127.0.0.1:3000"})
    assert answer.status_code == 503
    assert answer.json()["detail"] == "GitHub could not be reached just now. Try again."
