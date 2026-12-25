"""Operator-scoped worker entry points. Provider approval checks remain mandatory."""

from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace

from foundation.authorization import Principal, current_membership
from foundation.store import ConnectorOperation, MageOperationRecord, MageProposalRecord

_executor = ContextVar("scoped_worker_principal", default=None)


def current_worker_principal():
    return _executor.get()


def worker_actor(user_id, workspace_id, operation_id):
    """Actor for a queued operation; current membership is still checked at each use.

    Inside an installed worker boundary this is the scoped principal. Without one (allowed only
    outside production) it is a principal limited to the operation's workspace.
    """
    principal = _executor.get()
    if principal is None:
        principal = WorkerScope("unscoped", workspace_id, "").principal(user_id, operation_id)
    elif (principal.user_id, principal.scoped_workspace_id) != (user_id, workspace_id):
        raise PermissionError("Operation actor does not match the worker's authority.")
    return SimpleNamespace(user_id=user_id, principal=principal)


def operator_actor(user_id, workspace_id):
    """Actor for operator-process provisioning, which has no HTTP or model entry point."""
    return SimpleNamespace(
        user_id=user_id,
        principal=Principal(
            user_id,
            "operator:provisioning",
            kind="service",
            authentication_method="operator_process",
            channel="operator",
            scoped_workspace_id=workspace_id,
        ),
    )


@dataclass(frozen=True)
class WorkerScope:
    worker_id: str
    workspace_id: str
    provider: str

    def principal(self, actor_id, operation_id):
        return Principal(
            actor_id,
            "worker:" + self.worker_id,
            kind="worker",
            credential_id=operation_id,
            authentication_method="operator_process",
            channel="worker",
            scoped_workspace_id=self.workspace_id,
        )


def install_worker_boundaries(app, *, production):
    entries = {
        "aws": ("pending_cloud_stop_ids", "run_cloud_stop"),
        "azure": ("pending_azure_deallocation_ids", "run_azure_deallocation"),
        "gcp": ("pending_gcp_stop_ids", "run_gcp_stop"),
        "kubernetes": ("pending_kube_restart_ids", "run_kube_restart"),
        "local": ("pending_local_launch_ids", "run_local_launch"),
        "mage": ("pending_mage_run_ids", "run_mage_pipeline_run"),
    }

    def scoped(provider, worker_id):
        scope = getattr(app.state, "worker_scope", None)
        if scope is None and not production:
            return None
        if not isinstance(scope, WorkerScope) or (scope.provider, scope.worker_id) != (provider, worker_id):
            raise PermissionError("Configure the worker's explicit provider and workspace scope.")
        return scope

    def allowed(provider, operation_id, scope):
        if scope is None:
            return True
        with app.state.database() as db:
            record = db.get(
                MageOperationRecord if provider == "mage" else ConnectorOperation, operation_id, populate_existing=True
            )
            if record is None or record.workspace_id != scope.workspace_id:
                return False
            if provider == "mage":
                proposal = (
                    db.get(MageProposalRecord, record.proposal_id, populate_existing=True)
                    if record.proposal_id
                    else None
                )
                actor_id = proposal.created_by if proposal and proposal.workspace_id == record.workspace_id else None
            else:
                actor_id = record.actor_id
            if not actor_id or not current_membership(db, actor_id, record.workspace_id):
                return False
            return scope.principal(actor_id, record.id)

    def pending_wrapper(provider, original):
        def pending(worker_id, **kwargs):
            scope = scoped(provider, worker_id)
            return tuple(op for op in original(worker_id, **kwargs) if allowed(provider, op, scope))

        return pending

    def run_wrapper(provider, original):
        def run(operation_id, worker_id, **kwargs):
            scope = scoped(provider, worker_id)
            principal = allowed(provider, operation_id, scope)
            if not principal:
                raise PermissionError("Operation is outside this worker's current authority.")
            token = _executor.set(principal if isinstance(principal, Principal) else None)
            try:
                return original(operation_id, worker_id, **kwargs)
            finally:
                _executor.reset(token)

        return run

    for provider, (pending_name, run_name) in entries.items():
        if not hasattr(app.state, run_name) or not hasattr(app.state, pending_name):
            continue
        setattr(app.state, pending_name, pending_wrapper(provider, getattr(app.state, pending_name)))
        setattr(app.state, run_name, run_wrapper(provider, getattr(app.state, run_name)))
    # The older AWS alias must enforce the identical boundary.
    if hasattr(app.state, "run_cloud_stop"):
        app.state.run_controlled_cloud_stop = app.state.run_cloud_stop
