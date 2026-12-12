"""Bounded polling of the durable, typed cloud connector queue, with an independently launchable worker lifecycle."""

from __future__ import annotations

import argparse
import importlib
import os
import signal
import sys
import time

import httpx
from fastapi import HTTPException


def drain_cloud_stops(application, worker_id: str, *, provider="aws") -> dict[str, str]:
    """Run on the operator-configured worker, with no public dispatch endpoint."""
    results = {}
    pending, run = {
        "aws": ("pending_cloud_stop_ids", "run_cloud_stop"),
        "azure": ("pending_azure_deallocation_ids", "run_azure_deallocation"),
        "gcp": ("pending_gcp_stop_ids", "run_gcp_stop"),
        "kubernetes": ("pending_kube_restart_ids", "run_kube_restart"),
        "local": ("pending_local_launch_ids", "run_local_launch"),
        "mage": ("pending_mage_run_ids", "run_mage_pipeline_run"),
    }[provider]
    list_pending, execute = getattr(application.state, pending), getattr(application.state, run)
    for operation_id in list_pending(worker_id, reconcile=True):
        try:
            receipt = execute(operation_id, worker_id, reconcile=True)
        except (HTTPException, httpx.HTTPError, PermissionError, LookupError, ValueError, TimeoutError):
            results[operation_id] = "NOT_RECONCILED"
        else:
            results[operation_id] = receipt["status"]
    for operation_id in list_pending(worker_id):
        try:
            receipt = execute(operation_id, worker_id)
        except (HTTPException, httpx.HTTPError, PermissionError, LookupError, ValueError, TimeoutError):
            results[operation_id] = "NOT_DISPATCHED"
        else:
            results[operation_id] = receipt["status"]
    return results


def load_cloud_authority(module_path: str):
    """Import the operator-configured authority factory and return (AwsReadAdapter, ProductionCloudAuthority).

    The factory must be callable as ``build_cloud_authority()`` and must return the explicit
    production AWS adapter and the production cloud authority. Anything else fails closed.
    """
    from foundation.v3.aws_engineering import AwsReadAdapter
    from foundation.v3.cloud_governance import ProductionCloudAuthority

    module = importlib.import_module(module_path)
    factory = getattr(module, "build_cloud_authority", None)
    if not callable(factory):
        raise ValueError(f"{module_path} must define a callable build_cloud_authority().")
    result = factory()
    try:
        adapter, authority = result
    except (TypeError, ValueError) as exc:
        raise ValueError("build_cloud_authority() must return (AwsReadAdapter, ProductionCloudAuthority).") from exc
    if not isinstance(adapter, AwsReadAdapter) or not isinstance(authority, ProductionCloudAuthority):
        raise ValueError("The authority factory returned an unexpected adapter or authority.")
    return adapter, authority


def run_cloud_worker_loop(application, worker_id: str, *, max_polls: int = 0, interval_s: float = 5.0, provider="aws") -> int:
    """Poll the durable queue until interrupted (SIGINT/SIGTERM) or ``max_polls`` is reached.

    Returns the number of completed polls. The loop never replays an uncertain stop itself;
    ``drain_cloud_stops`` reconciles first and only dispatches operations that are still queued.
    """
    stop_requested = False

    def request_stop(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    installable = (signal.SIGINT, signal.SIGTERM)
    previous: dict = {}
    for sig in installable:
        try:
            previous[sig] = signal.getsignal(sig)
            signal.signal(sig, request_stop)
        except (ValueError, OSError):
            pass

    polls = 0
    try:
        while not stop_requested and (max_polls <= 0 or polls < max_polls):
            if provider == "aws":
                drain_cloud_stops(application, worker_id)
            else:
                drain_cloud_stops(application, worker_id, provider=provider)
            polls += 1
            if max_polls > 0 and polls >= max_polls:
                break
            if not stop_requested:
                time.sleep(interval_s)
    finally:
        for sig, handler in previous.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass
    return polls


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cloud-worker", description="MercurivOps governed cloud stop worker")
    parser.add_argument("--database-url", default=os.getenv("MERCURIVOPS_DATABASE", ""))
    parser.add_argument("--authority-module", default=os.getenv("MERCURIVOPS_CLOUD_AUTHORITY_MODULE", ""))
    parser.add_argument("--workspace-id", default=os.getenv("MERCURIVOPS_WORKER_WORKSPACE", ""))
    parser.add_argument("--provider", choices=("aws", "azure", "gcp", "kubernetes", "local", "mage"), default="aws")
    parser.add_argument("--max-polls", type=int, default=0)
    parser.add_argument("--interval", type=float, default=5.0)
    args = parser.parse_args(argv)

    if not args.database_url:
        print("Set MERCURIVOPS_DATABASE or pass --database-url to the durable operation database.", file=sys.stderr)
        return 2
    if os.getenv("MERCURIVOPS_PERSISTENCE_MODE") == "production" and not args.workspace_id:
        print("Production workers require an explicit --workspace-id scope.", file=sys.stderr)
        return 2
    if args.provider not in ("local", "mage") and not args.authority_module:
        print("Set MERCURIVOPS_CLOUD_AUTHORITY_MODULE or pass --authority-module to an operator module exposing "
              "build_cloud_authority().", file=sys.stderr)
        return 2
    if args.interval <= 0:
        print("Poll interval must be positive.", file=sys.stderr)
        return 2
    worker_id = "local-worker"
    if args.provider in ("local", "mage"):
        options = {}
        if args.provider == "mage":
            worker_id = "mage-worker"
    else:
        try:
            if args.provider == "aws":
                adapter, authority = load_cloud_authority(args.authority_module)
                options = {"aws_read_adapter": adapter, "production_cloud": authority}
            elif args.provider == "azure":
                from foundation.v3.azure_cloud import AzureArmAdapter
                from foundation.v3.azure_governance import AzureMutationAuthority

                module = importlib.import_module(args.authority_module)
                adapter, authority = module.build_azure_authority()
                if not isinstance(adapter, AzureArmAdapter) or not isinstance(authority, AzureMutationAuthority):
                    raise ValueError("Unexpected Azure authority type.")
                options = {"azure_arm": adapter, "azure_authority": authority}
            elif args.provider == "gcp":
                from foundation.v3.google_cloud import GcpComputeAdapter
                from foundation.v3.google_governance import GcpMutationAuthority

                module = importlib.import_module(args.authority_module)
                adapter, authority = module.build_gcp_authority()
                if not isinstance(adapter, GcpComputeAdapter) or not isinstance(authority, GcpMutationAuthority):
                    raise ValueError("Unexpected GCP authority type.")
                options = {"gcp_adapter": adapter, "gcp_authority": authority}
            else:
                from foundation.v3.kubernetes import KubeAdapter
                from foundation.v3.kubernetes_governance import KubeMutationAuthority

                module = importlib.import_module(args.authority_module)
                adapter, authority = module.build_kube_authority()
                if not isinstance(adapter, KubeAdapter) or not isinstance(authority, KubeMutationAuthority):
                    raise ValueError("Unexpected Kubernetes authority type.")
                options = {"kube_adapter": adapter, "kube_authority": authority}
            worker_id = authority.worker_id
        except Exception as exc:
            print(f"Failed to load cloud authority ({type(exc).__name__}).", file=sys.stderr)
            return 2

    # The module also constructs its default app during import. Bind the
    # explicitly selected worker database before that import can touch storage.
    os.environ["MERCURIVOPS_DATABASE"] = args.database_url
    from foundation.app import create_app

    application = create_app(args.database_url, **options)
    if args.workspace_id:
        from foundation.worker_authority import WorkerScope
        application.state.worker_scope = WorkerScope(worker_id, args.workspace_id, args.provider)
    application.state.prepare_database()
    run_cloud_worker_loop(application, worker_id, max_polls=args.max_polls,
                          interval_s=args.interval, provider=args.provider)
    return 0


if __name__ == "__main__":
    sys.exit(main())
