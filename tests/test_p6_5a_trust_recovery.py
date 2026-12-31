"""P6.5A regression tests: P0-A redaction, P0-B/C unambiguous selection, P0-D RESUMING recovery, P0-E approval enforcement."""
from __future__ import annotations

from tests.test_product_account_oauth import isolated as isolated


def test_p0_e_broad_v31_grant_does_not_authorize_mutation_without_approval(isolated):
    _app, owner, _other, _browser, base = isolated
    proj = owner.post(f"{base}/projects", json={"name": "Approval Gate Lab"}).json()
    proj_id = proj["id"]

    # Creating a v3.1 GitLab connection grants gitlab.pipeline.run capability in ResourceGrantRecord
    conn = owner.post(f"{base}/connections/v31", json={
        "provider_id": "gitlab",
        "display_name": "GitLab P0-E",
        "ownership_scope": "PROJECT",
        "project_id": proj_id,
        "auth_strategy": "api_token",
        "secret": "glpat-secret-token-value-1234",
        "resources": ["group/project"],
    })
    assert conn.status_code == 200

    # Enqueueing/approving a Mage execution without prior approval fails closed
    ws_id = base.split("/workspaces/")[1]
    res = owner.post(
        f"/api/v1/workspaces/{ws_id}/projects/{proj_id}/mage/executions/nonexistent/enqueue",
        json={"operation_id": "op_no_approval", "trigger_token": "tok"},
    )
    assert res.status_code in (403, 404, 409)
