"""A Helm chart and image workflow are prepared as ordinary changes; nothing is written before approval."""
import pytest
import yaml

from foundation.v3.change_review import syntax_problems
from foundation.v3.kubernetes_files import kubernetes_files
from tests.test_chat_plan_changes import CHAT, _approve, _shown, _untouched, chat, world  # noqa: F401


def test_files_use_the_dockerfile_port_and_are_valid_yaml():
    files = kubernetes_files("Owner/My_App", "main", "FROM python\nEXPOSE 5000\n")
    assert yaml.safe_load(files["deploy/helm/my-app/values.yaml"])["service"]["port"] == 5000
    assert yaml.safe_load(files["deploy/helm/my-app/Chart.yaml"])["name"] == "my-app"
    workflow = yaml.safe_load(files[".github/workflows/publish-image.yml"])
    assert workflow["permissions"] == {"contents": "read", "packages": "write"}
    assert "ghcr.io/owner/my_app:latest" in files[".github/workflows/publish-image.yml"]
    assert syntax_problems({}, files) == []


@pytest.mark.parametrize("dockerfile", [None, "FROM python\n"])
def test_it_asks_for_what_is_missing(dockerfile):
    with pytest.raises(ValueError, match="Ask in chat"):
        kubernetes_files("o/r", "main", dockerfile)


def test_the_chart_becomes_changes_to_approve(chat):  # noqa: F811
    chat.harness.trees[chat.head]["Dockerfile"] = "FROM python\nEXPOSE 8080\n"
    _approve(chat)
    chat.send()  # makes the conversation
    done = chat.client.post(f"{chat.api}/projects/p/helm/proposal", json={"conversation_id": CHAT})
    assert done.status_code == 200, done.text
    proposal = next(item for item in _shown(chat) if item["id"] == done.json()["proposal_id"])
    assert proposal["status"] == "PROPOSED" and proposal["changes_workflows"] is True
    assert len(proposal["files"]) == 5 and _untouched(chat)
