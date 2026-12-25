"""Google Cloud Compute Engine execution on the shared cloud governance tables."""

import json

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from foundation import plans
from foundation.store import CloudOwnershipRecord, CloudResourceReservation, ConnectorOperation, ResourceGrantRecord
from foundation.v3.cloud_governance import (
    CloudOwnership,
    CloudResource,
    authorize_stop,
    price_reviewed_stop,
    require_native_ownership,
)
from foundation.v3.connection_broker import ResourceGrantView, check_resource_authority
from foundation.v3.google_cloud import (
    PROVIDER,
    GcpAsyncObservation,
    GcpResourceRequest,
    GcpStopCheckpoint,
    zone_region,
)
from foundation.v3.google_governance import REGISTER, STOP, GcpStopIntent, gcp_instance_key
from foundation.worker_authority import operator_actor, worker_actor


class GoogleMutations:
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
        identity = connection.gcp_identity
        if identity.project_id != resource.account_id or gcp_instance_key(identity, resource.resource_id) != resource.canonical_id:
            raise HTTPException(403, "GCP resource does not match the verified connection.")
        grant_id = plans.fingerprint(f"{resource.connection_id}:{resource.canonical_id}:{purpose}")[:32]
        stored = db.get(ResourceGrantRecord, grant_id, populate_existing=True)
        if stored is None or stored.status != "ACTIVE" or (
            stored.workspace_id, stored.project_id, stored.connection_id, stored.actor_id, stored.resource_id
        ) != (resource.workspace_id, resource.project_id, resource.connection_id, actor.user_id, resource.canonical_id):
            raise HTTPException(403, "An exact GCP management grant is required.")
        grant = ResourceGrantView.model_validate_json(stored.grant_json)
        allowed, _ = check_resource_authority(db,
            actor_id=actor.user_id, actor_role="owner", workspace_id=resource.workspace_id,
            connection=connection, grant=grant, operation_id=purpose,
        )
        if not allowed or grant.provider_id != PROVIDER or grant.resource_id != resource.canonical_id:
            raise HTTPException(403, "An exact GCP management grant is required.")
        return row.revision, identity, grant

    def provision(self, resource, owner_id):
        """Called by the operator, outside the API and model tool registry."""
        actor = operator_actor(owner_id, resource.workspace_id)
        with self.factory() as db:
            self.control(db, resource.workspace_id)
            _, connection = self.connection(
                db, actor, resource.workspace_id, resource.project_id, resource.connection_id, connected=True,
            )
            identity = connection.gcp_identity
            if identity.project_id != resource.account_id or gcp_instance_key(identity, resource.resource_id) != resource.canonical_id:
                raise PermissionError("GCP grant scope does not match.")
            review = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
            ids = []
            for purpose in (REGISTER, STOP):
                grant_id = plans.fingerprint(f"{resource.connection_id}:{resource.canonical_id}:{purpose}")[:32]
                if db.get(ResourceGrantRecord, grant_id):
                    raise PermissionError("Existing GCP grants require a reviewed transition.")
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
                       "allowed", "Operator reviewed exact GCP grants.")
            db.commit()
            return tuple(ids)

    def observe_target(self, db, actor, workspace, project, connection_id, body):
        self.control(db, workspace)
        _, connection = self.connection(db, actor, workspace, project, connection_id, connected=True)
        identity = connection.gcp_identity
        key = gcp_instance_key(identity, body.resource_path)
        grant_id = plans.fingerprint(f"{connection_id}:{key}:{REGISTER}")[:32]
        record = db.get(ResourceGrantRecord, grant_id)
        grant = ResourceGrantView.model_validate_json(record.grant_json) if record else None
        allowed, _ = check_resource_authority(db,
            actor_id=actor.user_id, actor_role="owner", workspace_id=workspace,
            connection=connection, grant=grant, operation_id=REGISTER,
        )
        if (not allowed or record.status != "ACTIVE" or record.actor_id != actor.user_id or record.project_id != project
                or grant.provider_id != PROVIDER or grant.resource_id != key):
            raise HTTPException(403, "An exact GCP registration grant is required.")
        db.rollback()
        evidence = self.adapter.inspect(connection_id, identity, GcpResourceRequest(resource_path=body.resource_path))
        if evidence.resource_path != body.resource_path or not evidence.zone:
            raise HTTPException(409, "GCP did not confirm the exact instance and zone.")
        return CloudResource(
            workspace_id=workspace, project_id=project, connection_id=connection_id,
            account_id=identity.project_id, region=zone_region(evidence.zone), resource_id=body.resource_path, canonical_id=key,
        ), evidence

    def register(self, db, actor, workspace, project, connection_id, body):
        resource, evidence = self.observe_target(db, actor, workspace, project, connection_id, body)
        revision, _, grant = self.scope(db, actor, resource, REGISTER)
        review = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
        if review.numeric_id and review.numeric_id != evidence.numeric_id:
            raise HTTPException(409, "Reviewed ownership does not match the current instance identity.")
        claim_id = self.identifier()
        self.reserve(db, [resource.canonical_id], workspace, project, claim_id, "registration", actor.user_id, self.now() + 30)
        db.add(CloudOwnershipRecord(
            canonical_id=resource.canonical_id, ownership_json=review.model_dump_json(), connection_revision=revision,
            registration_grant_id=grant.grant_id, registration_grant_revision=grant.revision, registered_by=actor.user_id,
        ))
        try:
            self.audit(db, workspace, actor.user_id, REGISTER, resource.canonical_id, "allowed", "Reviewed non-production instance.")
            self.release(db, claim_id, workspace, project, "registration")
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Existing ownership requires a reviewed transition.") from None
        return review

    def ownership(self, db, actor, resource, revision):
        record = db.get(CloudOwnershipRecord, resource.canonical_id, populate_existing=True)
        if record is None or record.connection_revision != revision or record.registered_by != actor.user_id:
            raise PermissionError("Current GCP ownership registration is required.")
        _, _, grant = self.scope(db, actor, resource, REGISTER)
        if (grant.grant_id, grant.revision) != (record.registration_grant_id, record.registration_grant_revision):
            raise PermissionError("Registration authority changed.")
        stored = CloudOwnership.model_validate_json(record.ownership_json)
        current = require_native_ownership(resource, self.authority.reviewed_ownership(resource), self.now())
        if current != stored:
            raise PermissionError("Reviewed GCP ownership changed.")
        return stored

    def quote(self, resource, **options):
        return price_reviewed_stop(
            resource, self.authority.pricing(resource), provider="gcp", product="compute.instance", **options,
        )

    def validate(self, db, actor, intent, approved_digest):
        resource = intent.resource
        control = self.control(db, resource.workspace_id)
        revision, identity, grant = self.scope(db, actor, resource, STOP)
        if (revision, identity, grant.grant_id, grant.revision, actor.user_id, control["revision"]) != (
            intent.connection_revision, intent.identity, intent.grant_id, intent.grant_revision, intent.actor_id, intent.policy_revision,
        ):
            raise HTTPException(409, "GCP connection, grant or policy changed.")
        ownership = self.ownership(db, actor, resource, revision)
        quote = self.quote(
            resource, instance_type=intent.cost.instance_type, maximum=intent.cost.approved_maximum,
            horizon_hours=intent.cost.horizon_hours, now=self.now(), expires_at=intent.cost.expires_at,
        )
        authorize_stop(intent, approved_digest, actor_role="owner", now=self.now(), control=control)
        if (ownership, quote) != (intent.ownership, intent.cost):
            raise HTTPException(409, "GCP ownership or pricing changed.")

    def prepare(self, db, actor, workspace, project, connection_id, body, conversation_id=None):
        resource, observation = self.observe_target(db, actor, workspace, project, connection_id, body)
        if observation.status != "RUNNING" or not observation.machine_type or not observation.numeric_id:
            raise HTTPException(409, "A running GCP instance with a known machine type and immutable ID is required.")
        if observation.has_local_ssd:
            raise HTTPException(409, "Local SSD instances are not eligible for governed stop.")
        control = self.control(db, workspace)
        revision, identity, grant = self.scope(db, actor, resource, STOP)
        ownership = self.ownership(db, actor, resource, revision)
        if ownership.numeric_id and ownership.numeric_id != observation.numeric_id:
            raise HTTPException(409, "The GCP instance identity changed since ownership registration.")
        deadline = min(self.now() + 300, ownership.valid_until)
        quote = self.quote(
            resource, instance_type=observation.machine_type, maximum=body.maximum_incremental_usd,
            horizon_hours=body.horizon_hours, now=self.now(), expires_at=deadline,
        )
        intent = GcpStopIntent(
            resource=resource, identity=identity, actor_id=actor.user_id, connection_revision=revision,
            grant_id=grant.grant_id, grant_revision=grant.revision, ownership=ownership, cost=quote,
            policy_revision=control["revision"], deadline=deadline, numeric_id=observation.numeric_id,
        )
        self.validate(db, actor, intent, intent.digest())
        row = ConnectorOperation(
            id=self.identifier(), workspace_id=workspace, project_id=project, connector_id=PROVIDER,
            instance_id=connection_id, capability_id=STOP, actor_id=actor.user_id, operation_digest=intent.digest(),
            idempotency_key=plans.fingerprint(f"{STOP}:{resource.canonical_id}:{ownership.revision}"),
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
            workspace, project, actor.user_id, STOP,
        ):
            raise HTTPException(404, "GCP stop operation not found.")
        self.scope(db, actor, self.intent(row).resource, STOP)
        return row

    @staticmethod
    def intent(row):
        return GcpStopIntent.model_validate_json(plans.canonical(json.loads(row.payload_json)["intent"]))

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
            raise HTTPException(409, "GCP proposal is no longer pending.")
        self.audit(db, workspace, actor.user_id, STOP + ".approve", row.id, "allowed", approval)
        db.commit()
        return self.details(row)

    def pending(self, worker_id, *, reconcile=False):
        self.worker(worker_id)
        with self.factory() as db:
            states = ("DISPATCH_INTENT", "OBSERVING", "RECONCILIATION_REQUIRED") if reconcile else ("QUEUED",)
            rows = db.scalars(select(ConnectorOperation).where(
                ConnectorOperation.capability_id == STOP, ConnectorOperation.status.in_(states),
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
            raise PermissionError("Unrecognized GCP worker.")

    def run(self, operation_id, worker_id, *, reconcile=False):
        self.worker(worker_id)
        with self.factory() as db:
            row = db.get(ConnectorOperation, operation_id)
            if row is None or row.capability_id != STOP:
                raise LookupError("GCP stop operation not found.")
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
            raise PermissionError("Exact trusted GCP approval is missing.")
        self.validate(db, actor, intent, approval)
        request = GcpResourceRequest(resource_path=resource.resource_id)
        evidence = self.adapter.inspect(resource.connection_id, intent.identity, request)
        if (evidence.resource_path, evidence.status, evidence.machine_type) != (
            resource.resource_id, intent.precondition, intent.cost.instance_type,
        ):
            raise PermissionError("GCP instance precondition changed after approval.")
        if evidence.numeric_id != intent.numeric_id:
            raise PermissionError("GCP instance identity changed after approval.")
        if evidence.has_local_ssd:
            raise PermissionError("Local SSD instances are not eligible for governed stop.")
        operation_id = row.id
        db.rollback()
        self.validate(db, actor, intent, approval)
        receipt = {"worker_id": worker_id, "lease_expires_at": self.now() + 90, "provider_accepted": False,
                   "request_id": "mvo-" + operation_id}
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
                raise PermissionError("GCP reservation or dispatch deadline is unavailable.")
        except (HTTPException, ValueError, PermissionError):
            self.save(db, row, "BLOCKED_BEFORE_DISPATCH", receipt, release=True)
            return self.details(row)
        try:
            accepted = self.adapter.begin_stop(resource.connection_id, intent.identity, request, request_id=receipt["request_id"])
        except Exception:
            accepted = GcpAsyncObservation(status="Unknown")
        if not self.poll_matches_resource(accepted, resource):
            accepted = accepted.model_copy(update={"operation_name": None, "zone": None})
        stamp = self.now()
        checkpoint = GcpStopCheckpoint(
            connection_id=resource.connection_id, identity=intent.identity, resource=request,
            operation_deadline=stamp + 900, next_probe_at=stamp + 5, accepted=accepted,
        )
        self.save(db, row, "OBSERVING", {
            "provider_accepted": accepted.status != "Unknown", "request_id": accepted.request_id,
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
        revision, identity, grant = self.scope(db, actor, resource, STOP)
        if (revision, identity, grant.grant_id, grant.revision) != (
            intent.connection_revision, intent.identity, intent.grant_id, intent.grant_revision,
        ):
            raise PermissionError("GCP observation authority changed.")
        stored = receipt.get("checkpoint")
        request = GcpResourceRequest(resource_path=resource.resource_id)
        checkpoint = GcpStopCheckpoint.model_validate_json(plans.canonical(stored)) if stored else (
            GcpStopCheckpoint(connection_id=resource.connection_id, identity=identity, resource=request,
                              operation_deadline=stamp + 900, next_probe_at=stamp,
                              accepted=GcpAsyncObservation(status="Unknown"))
        )
        if (checkpoint.identity, checkpoint.resource, checkpoint.connection_id) != (identity, request, resource.connection_id):
            raise PermissionError("GCP checkpoint scope changed.")
        if not self.poll_matches_resource(checkpoint.accepted, resource):
            raise PermissionError("GCP operation reference no longer matches the instance scope.")
        try:
            if stamp >= checkpoint.operation_deadline or checkpoint.outcome == "reconciliation_required":
                observed = self.adapter.inspect(resource.connection_id, identity, request)
                checkpoint = checkpoint.model_copy(update={
                    "observed_instance_status": observed.status, "next_probe_at": stamp + 60,
                    "outcome": "stopped_observed" if observed.status == "TERMINATED" else "reconciliation_required",
                })
            else:
                checkpoint = self.adapter.advance_stop(checkpoint, now=stamp)
        except Exception:
            checkpoint = checkpoint.model_copy(update={"outcome": "reconciliation_required", "next_probe_at": stamp + 30})
        self.control(db, resource.workspace_id)
        if self.scope(db, actor, resource, STOP) != (revision, identity, grant):
            raise PermissionError("GCP observation authorization changed.")
        verified = checkpoint.outcome == "stopped_observed"
        status = "VERIFIED" if verified else (
            "RECONCILIATION_REQUIRED" if checkpoint.outcome == "reconciliation_required" else "OBSERVING"
        )
        self.save(db, row, status, {
            "provider_accepted": checkpoint.accepted.status != "Unknown", "request_id": checkpoint.accepted.request_id,
            "next_probe_at": checkpoint.next_probe_at, "observed_state": checkpoint.observed_instance_status,
            "operation_status": checkpoint.last_operation_status, "checkpoint": checkpoint.model_dump(mode="json"),
            "attribution": "STATE_OBSERVED_ATTRIBUTION_UNKNOWN" if verified else "UNRESOLVED",
        }, release=verified)
        return self.details(row)

    @staticmethod
    def poll_matches_resource(observation, resource):
        if not observation.operation_name:
            return True
        zone = resource.resource_id.split("/")[3] if resource.resource_id.startswith("projects/") and len(resource.resource_id.split("/")) >= 6 else None
        return observation.zone == zone

    def save(self, db, row, status, receipt, *, release=False):
        changed = db.execute(update(ConnectorOperation).where(
            ConnectorOperation.id == row.id, ConnectorOperation.status == row.status,
            ConnectorOperation.result_json == row.result_json,
        ).values(status=status, result_json=plans.canonical(receipt), updated_at=self.now()))
        if changed.rowcount and release:
            self.release(db, row.id, row.workspace_id, row.project_id, "native")
        db.commit()
