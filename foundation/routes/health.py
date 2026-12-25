"""Health, readiness, metrics and runtime-status routes (extracted from foundation/app.py)."""
import sys
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import text

from foundation.agent_runtime import DEEPAGENTS_AVAILABLE
from foundation.observability.metrics import render_prometheus_metrics
from foundation.persistence import require_checkpoint_schema, require_revision
from foundation.v3.composio_adapter import (
    ALLOWED_GITHUB_READ_TOOLS,
    ManagedExecutionStartupState,
    composio_policy_fingerprint,
    get_app_composio_session_manager,
    managed_provider_available,
    resolve_app_managed_provider_config,
)
from foundation.v3.managed_observability import get_app_managed_metrics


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

    def _refresh_managed_gauges():
        metrics = get_app_managed_metrics(app.state)
        state = getattr(app.state, "managed_execution_startup", None)
        resolution = resolve_app_managed_provider_config(app.state)
        if isinstance(state, ManagedExecutionStartupState):
            mode = state.execution_mode
            configured = state.composio_configured
            production_guard_active = state.production_guard_active
            break_glass = bool(state.break_glass_ack)
            invalid_mode = state.invalid_mode
            explicitly_configured = state.explicitly_configured
        else:
            mode = resolution.execution_mode
            configured = resolution.credential_configured
            explicitly_configured = resolution.execution_mode_explicit
            production_guard_active = resolution.production
            break_glass = False
            invalid_mode = mode == "invalid"
        configured = bool(configured or managed_provider_available(app.state))
        cache_entries = len(get_app_composio_session_manager(app.state)._cache)
        metrics.set_gauge("mercurivops_managed_execution_mode", 1, mode=mode)
        metrics.set_gauge("mercurivops_managed_execution_configured", 1 if configured else 0)
        metrics.set_gauge("mercurivops_managed_session_cache_entries", cache_entries)
        info = {
            "mode": mode,
            "configured": configured,
            "explicitly_configured": explicitly_configured,
            "production_guarded": production_guard_active,
            "break_glass_direct": break_glass,
            "invalid_mode": invalid_mode,
            "session_cache_entries": cache_entries,
            "policy_fingerprint": composio_policy_fingerprint({"github": ALLOWED_GITHUB_READ_TOOLS}),
        }
        return metrics, info

    @router.get("/metrics")
    def prometheus_metrics():
        metrics, _info = _refresh_managed_gauges()
        return Response(
            render_prometheus_metrics() + metrics.render_prometheus(),
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @router.get("/health/runtime")
    def runtime_health(db: Annotated[Any, Depends(get_db)]):
        try:
            db.execute(text("SELECT 1"))
        except Exception:
            raise HTTPException(503, "Database is not ready.") from None
        metrics, managed_info = _refresh_managed_gauges()
        managed_info["metrics"] = metrics.snapshot()
        return {
            "status": "ready",
            "deepagents_available": DEEPAGENTS_AVAILABLE,
            "runtime_engine": "deepagents" if DEEPAGENTS_AVAILABLE else "unavailable",
            "database_dialect": engine.dialect.name,
            "python_version": sys.version.split()[0],
            "python_prefix": None if production_persistence else sys.prefix,
            "managed_execution": managed_info,
        }
