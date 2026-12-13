"""Concurrent default-workspace creation across independent production app instances."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from foundation.store import Organization, User, Workspace
from tests.test_r11_postgres import initialize
from tests.test_r11_postgres import pg as pg
from tests.test_r12_postgres import issue, production_app

pytestmark = pytest.mark.postgres


def test_default_personal_workspace_serializes_across_app_instances(pg, monkeypatch):
    engine, factory = pg
    initialize(engine)
    with factory.begin() as db:
        db.add(User(id="p1-personal-owner", identity="email:p1@example.test", label="P1 fixture"))
    token = issue(factory, "p1-personal-owner")
    first, second = production_app(monkeypatch, engine), production_app(monkeypatch, engine)
    with TestClient(first, headers={"Authorization": "Bearer " + token}) as one, TestClient(second, headers={"Authorization": "Bearer " + token}) as two:
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda client: client.post("/api/v1/workspaces/personal"), [one, two]))
        assert [reply.status_code for reply in replies] == [200, 200]
        assert replies[0].json()["id"] == replies[1].json()["id"]
        assert one.get("/api/v1/workspaces").json()[0]["role"] == "owner"
    with factory() as db:
        assert len(list(db.scalars(select(Workspace)))) == 1
        assert len(list(db.scalars(select(Organization).where(Organization.kind == "PERSONAL")))) == 1
