"""A saved model setting is not a connection: a closed local model app must be reported as closed."""

import socket

from foundation import models


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_closed_local_model_app_is_named():
    port = closed_port()
    assert models.unreachable_local_address(f"http://127.0.0.1:{port}/v1/chat/completions") == f"127.0.0.1:{port}"


def test_a_running_local_model_app_is_not_reported():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        assert models.unreachable_local_address(f"http://127.0.0.1:{server.getsockname()[1]}/v1") is None


def test_services_elsewhere_are_never_contacted(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("must not open a connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    assert models.unreachable_local_address("https://api.groq.com/openai/v1/chat/completions") is None
    assert models.unreachable_local_address("") is None
