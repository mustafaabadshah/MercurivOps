"""Network-disabled API image smoke, invoked with an ephemeral synthetic key."""
import json
import os
import sys
from importlib.metadata import version
from pathlib import Path

from fastapi.testclient import TestClient

from foundation import app as api
from foundation.agent_runtime.runtime import MercurivOpsAgentRuntime
from foundation.persistence import SCHEMA_REVISION, PersistenceUnavailable

assert Path("/app/migrations/versions/r11_005_resource_context.py").exists()
assert not Path("/app/.git").exists()
assert not list(Path("/app/foundation").rglob("__pycache__"))
with TestClient(api.app) as client:
    assert client.get("/health").status_code == 200
    assert client.get("/ready").status_code == 200
os.environ["MERCURIVOPS_PERSISTENCE_MODE"] = "production"
for factory in (api.create_app, MercurivOpsAgentRuntime):
    try:
        factory()
    except PersistenceUnavailable:
        pass
    else:
        raise AssertionError("Production silently selected development storage.")
try:
    api.create_app("postgresql+psycopg://127.0.0.1:1/unavailable")
except PersistenceUnavailable as error:
    assert str(error) == "Production persistence is unavailable or incompatible."
else:
    raise AssertionError("Unavailable PostgreSQL passed production startup.")
print(json.dumps({
    "python": sys.version.split()[0],
    "revision": SCHEMA_REVISION,
    "versions": {package: version(package) for package in (
        "deepagents", "langgraph", "langgraph-checkpoint", "langgraph-checkpoint-postgres",
        "SQLAlchemy", "alembic", "psycopg",
    )},
    "imports_health_readiness_and_fail_closed_checks": "PASS",
}))
