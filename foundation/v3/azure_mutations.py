"""Azure VM execution on the shared cloud governance tables."""

import json
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from foundation import plans
from foundation.store import CloudOwnershipRecord, CloudResourceReservation, ConnectorOperation, ResourceGrantRecord
from foundation.v3.azure_cloud import PROVIDER, AzureAsyncObservation, AzureDeallocationCheckpoint, AzureResourceRequest
from foundation.v3.azure_governance import DEALLOCATE, REGISTER, AzureDeallocationIntent, azure_vm_key
from foundation.v3.cloud_governance import (
    CloudOwnership,
    CloudResource,
    authorize_stop,
    price_reviewed_stop,
    require_native_ownership,
)
from foundation.v3.connection_broker import ResourceGrantView, check_resource_authority
from foundation.worker_authority import operator_actor, worker_actor


class AzureMutations:
    def __init__(self, *, factory, adapter, authority, connection, control, reserve, release, audit, now, identifier):
        self.factory = factory
        self.adapter = adapter
        self.authority = authority
        self.connection = connection
        self.control = control
        self.reserve = reserve
        self.release = release
        self.audit = audit
        self.now = now
        self.identifier = identifier

    def scope(self, db, actor, resource, purpose):
        row, connection = self.connection(
            db, actor, resource.workspace_id, resource.project_id, resource.connection_id, connected=True,
        )
        identity = connection.azure_identity
        if (identity.subscription_id != resource.account_id
                or azure_vm_key(identity, resource.resource_id) != resource.canonical_id):
            raise HTTPException(403, "Azure resource does not match the verified connection.")
        grant_id = plans.fingerprint(f"{resource.connection_id}:{resource.canonical_id}:{purpose}")[:32]
        stored = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if stored is None or stored.status != "ACTIVE" or (
            stored.workspace_id, stored.project_id, stored.connection_id, stored.actor_id, stored.resource_id
        ) != (resource.workspace_id, resource.project_id, resource.connection_id, actor.user_id, resource.canonical_id):
            raise HTTPException(403, "An exact Azure management grant is required.")
        grant = ResourceGrantView.model_validate_json(stored.grant_json)
        allowed, _ = check_resource_authority(db,
            actor_id=actor.user_id, actor_role="owner", workspace_id=resource.workspace_id,
            connection=connection, grant=grant, operation_id=purpose,
        )
        if not allowed or grant.provider_id != PROVIDER or grant.resource_id != resource.canonical_id:
            raise HTTPException(403, "An exact Azure management grant is required.")
        return row.revision, identity, grant

    def provision(self, resource, owner_id):
        """Called by the operator, outside the API and model tool registry."""
        actor = operator_actor(owner_id, resource.workspace_id)
        with self.factory() as db:
            self.control(db, resource.workspace_id)
            _, connection = self.connection(
                db, actor, resource.workspace_id, resource.project_id, resource.connection_id, connected=True,
            )
            identity = connection.azure_identity
            if identity.subscription_id != resource.account_id or azure_vm_key(identity, resource.resource_id) != resource.canonical_id:
                raise PermissionError("Azure grant scope does not match.")
            review = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
            ids = []
            for purpose in (REGISTER, DEALLOCATE):
                grant_id = plans.fingerprint(f"{resource.connection_id}:{resource.canonical_id}:{purpose}")[:32]
                if db.get(ResourceGrantRecord, grant_id):
                    raise PermissionError("Existing Azure grants require a reviewed transition.")
                grant = ResourceGrantView(
                    grant_id=grant_id, connection_id=resource.connection_id, workspace_id=resource.workspace_id,
                    project_id=resource.project_id, actor_id=owner_id, provider_id=PROVIDER,
                    resource_id=resource.canonical_id, permitted_operations=[purpose], expires_at=review.valid_until,
                )
                db.add(ResourceGrantRecord(
                    id=grant_id, connection_id=resource.connection_id, workspace_id=resource.workspace_id,
                    project_id=resource.project_id, actor_id=owner_id, resource_id=resource.canonical_id,
                    status=grant.status, grant_json=grant.model_dump_json(), updated_at=self.now(),
                ))
                ids.append(grant_id)
            self.audit(db, resource.workspace_id, owner_id, REGISTER + ".grants", resource.canonical_id,
                       "allowed", "Operator reviewed exact Azure grants.")
            db.commit()
            return tuple(ids)

    def observe_target(self, db, actor, workspace, project, connection_id, body):
        self.control(db, workspace)
        _, connection = self.connection(db, actor, workspace, project, connection_id, connected=True)
        identity = connection.azure_identity
        key = azure_vm_key(identity, body.resource_id)
        # Project scope plus an existing read or management grant precedes the provider call.
        grant_id = plans.fingerprint(f"{connection_id}:{key}:{REGISTER}")[:32]
        record = db.get(ResourceGrantRecord, grant_id)
        grant = ResourceGrantView.model_validate_json(record.grant_json) if record else None
        allowed, _ = check_resource_authority(db,
            actor_id=actor.user_id, actor_role="owner", workspace_id=workspace,
            connection=connection, grant=grant, operation_id=REGISTER,
        )
        if (not allowed or record.status != "ACTIVE" or record.actor_id != actor.user_id or record.project_id != project
                or grant.provider_id != PROVIDER or grant.resource_id != key):
            raise HTTPException(403, "An exact Azure registration grant is required.")
        db.rollback()
        evidence = self.adapter.inspect(connection_id, identity, AzureResourceRequest(resource_id=body.resource_id))
        if evidence.resource_id != body.resource_id or not evidence.location:
            raise HTTPException(409, "ARM did not confirm the exact VM and location.")
        return CloudResource(
            workspace_id=workspace, project_id=project, connection_id=connection_id,
            account_id=identity.subscription_id, region=evidence.location, resource_id=body.resource_id, canonical_id=key,
        ), evidence

    def register(self, db, actor, workspace, project, connection_id, body):
        resource, _ = self.observe_target(db, actor, workspace, project, connection_id, body)
        revision, _, grant = self.scope(db, actor, resource, REGISTER)
        review = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
        claim_id = self.identifier()
        self.reserve(db, [resource.canonical_id], workspace, project, claim_id, "registration", actor.user_id, self.now() + 30)
        db.add(CloudOwnershipRecord(
            canonical_id=resource.canonical_id, ownership_json=review.model_dump_json(), connection_revision=revision,
            registration_grant_id=grant.grant_id, registration_grant_revision=grant.revision, registered_by=actor.user_id,
        ))
        try:
            self.audit(db, workspace, actor.user_id, REGISTER, resource.canonical_id, "allowed", "Reviewed non-production VM.")
            self.release(db, claim_id, workspace, project, "registration")
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Existing ownership requires a reviewed transition.") from None
        return review

    def ownership(self, db, actor, resource, revision):
        record = db.get(CloudOwnershipRecord, resource.canonical_id, populate_existing=True)
        if record is None or record.connection_revision != revision or record.registered_by != actor.user_id:
            raise PermissionError("Current Azure ownership registration is required.")
        _, _, grant = self.scope(db, actor, resource, REGISTER)
        if (grant.grant_id, grant.revision) != (record.registration_grant_id, record.registration_grant_revision):
            raise PermissionError("Registration authority changed.")
        stored = CloudOwnership.model_validate_json(record.ownership_json)
        current = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
        if current != stored:
            raise PermissionError("Reviewed Azure ownership changed.")
        return stored

    def quote(self, resource, **options):
        return price_reviewed_stop(
            resource, self.authority.pricing(resource), provider="azure", product="vm.compute", **options,
        )

    def validate(self, db, actor, intent, approved_digest):
        resource = intent.resource
        control = self.control(db, resource.workspace_id)
        revision, identity, grant = self.scope(db, actor, resource, DEALLOCATE)
        if (revision, identity, grant.grant_id, grant.revision, actor.user_id, control["revision"]) != (
            intent.connection_revision, intent.identity, intent.grant_id, intent.grant_revision, intent.actor_id, intent.policy_revision,
        ):
            raise HTTPException(409, "Azure connection, grant or policy changed.")
        ownership = self.ownership(db, actor, resource, revision)
        quote = self.quote(
            resource, instance_type=intent.cost.instance_type, maximum=intent.cost.approved_maximum,
            horizon_hours=intent.cost.horizon_hours, now=self.now(), expires_at=intent.cost.expires_at,
        )
        authorize_stop(intent, approved_digest, actor_role="owner", now=self.now(), control=control)
        if (ownership, quote) != (intent.ownership, intent.cost):
            raise HTTPException(409, "Azure ownership or pricing changed.")

    def prepare(self, db, actor, workspace, project, connection_id, body, conversation_id=None):
        resource, observation = self.observe_target(db, actor, workspace, project, connection_id, body)
        if observation.power_state != "running" or not observation.vm_size:
            raise HTTPException(409, "A running Azure VM with a known size is required.")
        control = self.control(db, workspace)
        revision, identity, grant = self.scope(db, actor, resource, DEALLOCATE)
        ownership = self.ownership(db, actor, resource, revision)
        deadline = min(self.now() + 300, ownership.valid_until)
        quote = self.quote(
            resource, instance_type=observation.vm_size, maximum=body.maximum_incremental_usd,
            horizon_hours=body.horizon_hours, now=self.now(), expires_at=deadline,
        )
        intent = AzureDeallocationIntent(
            resource=resource, identity=identity, actor_id=actor.user_id, connection_revision=revision,
            grant_id=grant.grant_id, grant_revision=grant.revision, ownership=ownership, cost=quote,
            policy_revision=control["revision"], deadline=deadline,
        )
        self.validate(db, actor, intent, intent.digest())
        row = ConnectorOperation(
            id=self.identifier(), workspace_id=workspace, project_id=project, connector_id=PROVIDER,
            instance_id=connection_id, capability_id=DEALLOCATE, actor_id=actor.user_id, operation_digest=intent.digest(),
            idempotency_key=plans.fingerprint(f"{DEALLOCATE}:{resource.canonical_id}:{ownership.revision}"),
            payload_json=plans.canonical({"intent": intent.model_dump(mode="json"), "conversation_id": conversation_id}),
            status="PENDING", deadline=deadline, created_at=self.now(), updated_at=self.now(),
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "A proposal already exists for this ownership revision.") from None
        return self.details(row)

    def operation(self, db, actor, workspace, project, operation_id):
        row = db.get(ConnectorOperation, operation_id, populate_existing=True)
        if row is None or (row.workspace_id, row.project_id, row.actor_id, row.capability_id) != (
            workspace, project, actor.user_id, DEALLOCATE,
        ):
            raise HTTPException(404, "Azure deallocation operation not found.")
        self.scope(db, actor, self.intent(row).resource, DEALLOCATE)
        return row

    @staticmethod
    def intent(row):
        return AzureDeallocationIntent.model_validate_json(plans.canonical(json.loads(row.payload_json)["intent"]))

    @staticmethod
    def details(row):
        receipt = json.loads(row.result_json)
        receipt.pop("checkpoint", None)
        return {"operation_id": row.id, "status": row.status, "digest": row.operation_digest,
                "intent": json.loads(row.payload_json)["intent"], "receipt": receipt}

    def approve(self, db, actor, workspace, project, operation_id, approval):
        row = self.operation(db, actor, workspace, project, operation_id)
        self.validate(db, actor, self.intent(row), approval)
        envelope = json.loads(row.payload_json)
        envelope.update(approval_digest=approval, approver_id=actor.user_id, approved_at=self.now())
        changed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == row.id, ConnectorOperation.status == "PENDING",
            ConnectorOperation.operation_digest == approval, ConnectorOperation.deadline > self.now(),
        ).values(status="QUEUED", payload_json=plans.canonical(envelope), updated_at=self.now()))
        if not changed.rowcount:
            raise HTTPException(409, "Azure proposal is no longer pending.")
        self.audit(db, workspace, actor.user_id, DEALLOCATE + ".approve", row.id, "allowed", approval)
        db.commit()
        return self.details(row)

    def pending(self, worker_id, *, reconcile=False):
        self.worker(worker_id)
        with self.factory() as db:
            states = ("DISPATCH_INTENT", "OBSERVING", "RECONCILIATION_REQUIRED") if reconcile else ("QUEUED",)
            rows = db.scalars(select(ConnectorOperation).where(
                ConnectorOperation.capability_id == DEALLOCATE, ConnectorOperation.status.in_(states),
            ).order_by(ConnectorOperation.updated_at, ConnectorOperation.id))
            due = []
            for row in rows:
                data = json.loads(row.result_json)
                if (not reconcile and row.deadline > self.now()) or (
                    reconcile and max(data.get("lease_expires_at", 0), data.get("next_probe_at", 0)) <= self.now()
                ):
                    due.append(row.id)
                    if len(due) == 4:
                        break
            return tuple(due)

    def worker(self, worker_id):
        if worker_id != self.authority.worker_id:
            raise PermissionError("Unrecognized Azure worker.")

    def run(self, operation_id, worker_id, *, reconcile=False):
        self.worker(worker_id)
        with self.factory() as db:
            row = db.get(ConnectorOperation, operation_id)
            if row is None or row.capability_id != DEALLOCATE:
                raise LookupError("Azure deallocation operation not found.")
            actor = worker_actor(row.actor_id, row.workspace_id, row.id)
            intent = self.intent(row)
            if reconcile:
                return self.reconcile(db, row, actor, intent)
            if row.status != "QUEUED":
                return self.details(row)
            return self.dispatch(db, row, actor, intent, worker_id)

    def dispatch(self, db, row, actor, intent, worker_id):
        resource = intent.resource
        envelope = json.loads(row.payload_json)
        approval = envelope.get("approval_digest", "")
        if envelope.get("approver_id") != actor.user_id:
            raise PermissionError("Exact trusted Azure approval is missing.")
        self.validate(db, actor, intent, approval)
        request = AzureResourceRequest(resource_id=resource.resource_id)
        evidence = self.adapter.inspect(resource.connection_id, intent.identity, request)
        if (evidence.resource_id, evidence.location, evidence.power_state, evidence.vm_size) != (
            resource.resource_id, resource.region, intent.precondition, intent.cost.instance_type,
        ):
            raise PermissionError("Azure VM precondition changed after approval.")
        operation_id = row.id
        db.rollback()
        self.validate(db, actor, intent, approval)
        receipt = {"worker_id": worker_id, "lease_expires_at": self.now() + 90, "provider_accepted": False}
        claim_json = plans.canonical(receipt)
        claimed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == operation_id, ConnectorOperation.status == "QUEUED",
            ConnectorOperation.operation_digest == approval, ConnectorOperation.deadline > self.now(),
        ).values(status="DISPATCH_INTENT", result_json=claim_json, updated_at=self.now()))
        if not claimed.rowcount:
            db.rollback()
            return self.details(row)
        self.reserve(db, [resource.canonical_id], resource.workspace_id, resource.project_id, operation_id,
                     "native", worker_id, receipt["lease_expires_at"])
        db.commit()
        try:
            self.validate(db, actor, intent, approval)
            reservation = db.get(CloudResourceReservation, resource.canonical_id, populate_existing=True)
            if (reservation is None or reservation.operation_id != operation_id or reservation.worker_id != worker_id
                    or reservation.lease_expires_at <= self.now() or intent.deadline - self.now() < 24):
                raise PermissionError("Azure reservation or dispatch deadline is unavailable.")
        except (HTTPException, ValueError, PermissionError):
            self.save(db, row, "BLOCKED_BEFORE_DISPATCH", receipt, release=True)
            return self.details(row)
        try:
            accepted = self.adapter.begin_deallocate(resource.connection_id, intent.identity, request)
        except Exception:
            accepted = AzureAsyncObservation(status="Unknown")
        if not self.poll_matches_resource(accepted, resource):
            accepted = accepted.model_copy(update={"poll": None})
        stamp = self.now()
        checkpoint = AzureDeallocationCheckpoint(
            connection_id=resource.connection_id, identity=intent.identity, resource=request,
            operation_deadline=stamp + 900, next_probe_at=stamp + accepted.retry_after, accepted=accepted,
        )
        self.save(db, row, "OBSERVING", {
            "provider_accepted": accepted.status == "Accepted", "request_id": accepted.request_id,
            "next_probe_at": checkpoint.next_probe_at, "checkpoint": checkpoint.model_dump(mode="json"),
        })
        return self.details(row)

    def reconcile(self, db, row, actor, intent):
        receipt = json.loads(row.result_json)
        stamp = self.now()
        if row.status not in {"DISPATCH_INTENT", "OBSERVING", "RECONCILIATION_REQUIRED"} or (
            max(receipt.get("lease_expires_at", 0), receipt.get("next_probe_at", 0)) > stamp
        ):
            return self.details(row)
        resource = intent.resource
        self.control(db, resource.workspace_id)
        revision, identity, grant = self.scope(db, actor, resource, DEALLOCATE)
        if (revision, identity, grant.grant_id, grant.revision) != (
            intent.connection_revision, intent.identity, intent.grant_id, intent.grant_revision,
        ):
            raise PermissionError("Azure observation authority changed.")
        stored = receipt.get("checkpoint")
        request = AzureResourceRequest(resource_id=resource.resource_id)
        checkpoint = AzureDeallocationCheckpoint.model_validate_json(plans.canonical(stored)) if stored else (
            AzureDeallocationCheckpoint(connection_id=resource.connection_id, identity=identity, resource=request,
                                        operation_deadline=stamp + 900, next_probe_at=stamp,
                                        accepted=AzureAsyncObservation(status="Unknown"))
        )
        if (checkpoint.identity, checkpoint.resource, checkpoint.connection_id) != (identity, request, resource.connection_id):
            raise PermissionError("Azure checkpoint scope changed.")
        if not self.poll_matches_resource(checkpoint.accepted, resource):
            raise PermissionError("Azure polling reference no longer matches the VM scope.")
        try:
            if stamp >= checkpoint.operation_deadline or checkpoint.outcome == "reconciliation_required":
                observed = self.adapter.inspect(resource.connection_id, identity, request)
                checkpoint = checkpoint.model_copy(update={
                    "observed_power_state": observed.power_state, "next_probe_at": stamp + 60,
                    "outcome": "deallocated_observed" if observed.power_state == "deallocated" else "reconciliation_required",
                })
            else:
                checkpoint = self.adapter.advance_deallocation(checkpoint, now=stamp)
        except Exception:
            checkpoint = checkpoint.model_copy(update={"outcome": "reconciliation_required", "next_probe_at": stamp + 30})
        self.control(db, resource.workspace_id)
        if self.scope(db, actor, resource, DEALLOCATE) != (revision, identity, grant):
            raise PermissionError("Azure observation authorization changed.")
        verified = checkpoint.outcome == "deallocated_observed"
        status = "VERIFIED" if verified else (
            "RECONCILIATION_REQUIRED" if checkpoint.outcome == "reconciliation_required" else "OBSERVING"
        )
        self.save(db, row, status, {
            "provider_accepted": checkpoint.accepted.status == "Accepted", "request_id": checkpoint.accepted.request_id,
            "next_probe_at": checkpoint.next_probe_at, "observed_state": checkpoint.observed_power_state,
            "arm_status": checkpoint.last_arm_status, "checkpoint": checkpoint.model_dump(mode="json"),
            "arm_poll_http_status": checkpoint.last_poll_http_status,
            "attribution": "STATE_OBSERVED_ATTRIBUTION_UNKNOWN" if verified else "UNRESOLVED",
        }, release=verified)
        return self.details(row)

    @staticmethod
    def poll_matches_resource(observation, resource):
        if not observation.poll:
            return True
        location = urlsplit(observation.poll.url).path.lower().split("/")
        return (len(location) >= 8 and location[-3] == resource.region
                and (location[3] != "resourcegroups" or location[4] == resource.resource_id.split("/")[4]))

    def save(self, db, row, status, receipt, *, release=False):
        changed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == row.id, ConnectorOperation.status == row.status,
            ConnectorOperation.result_json == row.result_json,
        ).values(status=status, result_json=plans.canonical(receipt), updated_at=self.now()))
        if changed.rowcount and release:
            self.release(db, row.id, row.workspace_id, row.project_id, "native")
        db.commit()
