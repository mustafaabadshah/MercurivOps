import hashlib

from test_m50_github_engineering import StatefulGitHubHarness, _bootstrap, _client


def test_m60_gitops_governed_pr_slice(tmp_path, monkeypatch, runtime_manifest_repository):
    harness = StatefulGitHubHarness()
    with _client(tmp_path, monkeypatch, harness=harness) as client:
        ws_id, proj_id, headers = _bootstrap(client)
        base_content = "apiVersion: apps/v1\nkind: Deployment\nspec:\n  replicas: 2\n"
        proposed_content = "apiVersion: apps/v1\nkind: Deployment\nspec:\n  replicas: 3\n"
        application = {
            "repository": harness.full_name, "base_commit": harness.branches["main"],
            "manifest_path": "apps/web/deployment.yaml", "target_cluster": "reviewed-cluster",
            "namespace": "staging", "resource_kind": "Deployment", "resource_name": "web",
            "desired_sha256": hashlib.sha256(base_content.encode()).hexdigest(),
        }
        prepared = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/gitops/change/prepare",
            headers=headers, json={"application": application, "base_content": base_content,
                                   "proposed_content": proposed_content},
        )
        assert prepared.status_code == 200
        change = prepared.json()
        assert change["proposed_sha256"] != change["base_sha256"]
        assert "-  replicas: 2" in change["diff"] and "+  replicas: 3" in change["diff"]

        proposal = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/gitops/proposal",
            headers=headers, json={"application": application, "base_content": base_content,
                                   "proposed_content": proposed_content, "target_branch": "gitops/web-replicas"},
        )
        assert proposal.status_code == 200, proposal.text
        prop_id = proposal.json()["proposal"]["proposal_id"]
        assert list(harness.branches) == ["main"]

        assert client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers, json={"operation_id": "op_gitops"},
        ).status_code == 409

        assert client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/approve",
            headers=headers,
            json={"approved_operations": ["github.branch.create", "github.commit.create", "github.pull.create"]},
        ).status_code == 200

        executed = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers, json={"operation_id": "op_gitops"},
        )
        assert executed.status_code == 200, executed.text
        data = executed.json()
        assert data["pull"]["verified"] is True and len(harness.pulls) == 1
        assert data["pull"]["head_branch"] == "gitops/web-replicas"

        replayed = client.post(
            f"/workspaces/{ws_id}/projects/{proj_id}/github/proposals/{prop_id}/execute",
            headers=headers, json={"operation_id": "op_gitops"},
        )
        assert replayed.status_code == 200 and len(harness.pulls) == 1
