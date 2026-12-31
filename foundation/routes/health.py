"""Health, readiness, metrics and runtime-status routes (extracted from foundation/app.py)."""
import sys
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import text

from foundation.agent_runtime import DEEPAGENTS_AVAILABLE
from foundation.observability.metrics import render_prometheus_metrics
from foundation.persistence import require_checkpoint_schema, require_revision


def install_health_routes(
    router: APIRouter,
    *,
    app: Any,
    get_db: Callable,
    engine: Any,
    vault: Callable,
    production_persistence: bool,
) -> None:
    @router.get("/health")
    def health():
        return {"status": "ok"}

    @router.get("/ready")
    def ready(db: Annotated[Any, Depends(get_db)]):
        try:
            db.execute(text("SELECT 1"))
            if production_persistence:
                require_revision(db.connection())
                require_checkpoint_schema(db.connection())
            vault()
        except Exception:
            raise HTTPException(503, "Control plane dependencies are not ready.") from None
        return {"status": "ready"}

    @router.get("/metrics")
    def prometheus_metrics():
        return Response(
            render_prometheus_metrics(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @router.get("/health/runtime")
    def runtime_health(db: Annotated[Any, Depends(get_db)]):
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            raise HTTPException(503, "Database is not ready.") from None
        return {
            "status": "ready",
            "deepagents_available": DEEPAGENTS_AVAILABLE,
            "runtime_engine": "deepagents" if DEEPAGENTS_AVAILABLE else "unavailable",
            "database_dialect": engine.dialect.name,
            "python_version": sys.version.split()[0],
            "python_prefix": None if production_persistence else sys.prefix,
        }
