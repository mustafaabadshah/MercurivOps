"""M61 governed local process deployment: real launch, independent health verification and cleanup."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from hashlib import sha256
from pathlib import Path
from typing import Literal

import httpx
from pydantic import Field

from foundation.v3.connector_contract import Contract

PROVIDER = "local"
LAUNCH = "local.process.launch"
EFFECTS = (
    "Launch a reviewed local process bound to loopback only.",
    "The process runs in a disposable execution workspace and is terminated on cleanup.",
)


def _source_digest(content: str) -> str:
    return sha256(content.encode()).hexdigest()


class LocalProcessIdentity(Contract):
    workspace_id: str
    project_id: str
    source_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    working_dir: str = Field(min_length=1, max_length=512)
    command: list[str] = Field(min_length=1)
    port: int = Field(ge=1024, le=65535)
    health_path: str = "/health"
    expected_marker: str = Field(min_length=1, max_length=128)
    deployment_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    engineering_digest: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class LocalProcessProposal(Contract):
    identity: LocalProcessIdentity
    actor_id: str
    policy_revision: str
    deadline: int
    operation: Literal["local.process.launch"] = LAUNCH
    effects: list[str] = Field(default_factory=lambda: list(EFFECTS))

    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()


class LocalProcessCheckpoint(Contract):
    identity: LocalProcessIdentity
    pid: int | None = None
    creation: str | None = None
    launch_deadline: int
    next_probe_at: int
    health_status: int | None = None
    observed_marker: bool = False
    outcome: Literal["awaiting_evidence", "healthy_observed", "reconciliation_required"] = "awaiting_evidence"


class LocalDeploymentAdapter:
    """Real subprocess launch with independent HTTP health verification; loopback only."""

    def __init__(self, *, python_executable: str | None = None):
        self.python_executable = python_executable

    def _process_creation(self, pid: int) -> str | None:
        """The process's start time, which tells it apart from a later process with the same number."""
        if os.name != "nt":
            try:
                # Fields after the command name: state first, start time twentieth.
                fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
                return None if fields[0] in {"Z", "X"} else fields[19]
            except (OSError, IndexError):
                return None
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-CimInstance Win32_Process -Filter \"ProcessId = {pid}\").CreationDate.ToString('yyyyMMddHHmmss')"],
                capture_output=True, text=True, timeout=15, check=False,
            )
            value = result.stdout.strip()
            return value or None
        except Exception:
            return None

    def launch(self, identity: LocalProcessIdentity) -> dict:
        if not Path(identity.working_dir).is_dir():
            raise PermissionError("The reviewed execution workspace is unavailable.")
        env = dict(__import__("os").environ)
        if identity.deployment_id:
            env["MERCURIVOPS_DEPLOYMENT_ID"] = identity.deployment_id
        exe = self.python_executable or "python"
        proc = subprocess.Popen(
            [exe, *identity.command], cwd=str(identity.working_dir),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
            start_new_session=os.name != "nt",  # its own process group, so stopping it also stops its children
        )
        creation = None
        for _ in range(5):
            creation = self._process_creation(proc.pid)
            if creation:
                break
            import time
            time.sleep(0.1)
        return {"pid": proc.pid, "port": identity.port, "creation": creation}

    def health(self, identity: LocalProcessIdentity) -> dict:
        response = httpx.get(f"http://127.0.0.1:{identity.port}{identity.health_path}", timeout=5.0, trust_env=False)
        marker = False
        try:
            body = response.json()
            marker = body.get("service") == identity.expected_marker
            if identity.deployment_id:
                marker = marker and body.get("deployment_id") == identity.deployment_id
        except ValueError:
            marker = False
        return {"status": response.status_code, "marker": marker, "body": response.text[:512]}

    def terminate(self, pid: int, *, expected_creation: str | None = None) -> dict:
        if expected_creation:
            current = self._process_creation(pid)
            if current is None or current != expected_creation:
                return {"terminated": False, "reason": "process identity mismatch",
                        "expected": expected_creation, "current": current}
        if os.name != "nt":
            return {"terminated": self._stop_posix(pid)}
        try:
            proc = subprocess.Popen(["taskkill", "/PID", str(pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            return {"terminated": proc.wait(timeout=10) == 0}
        except Exception:
            return {"terminated": False}

    def _stop_posix(self, pid: int) -> bool:
        if pid <= 1 or self._process_creation(pid) is None:
            return False
        try:
            if os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except OSError:
            return False
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.waitpid(pid, os.WNOHANG)  # collect it if this process started it
            except ChildProcessError:
                pass
            if self._process_creation(pid) is None:
                return True
            time.sleep(0.05)
        return False


class LocalDeploymentMutations:
    """Governed local launch: prepare, approve, dispatch, verify and cleanup on the durable queue."""

    def __init__(self, *, factory, adapter, authority, control, audit, now, identifier, revalidate_engineering=None):
        self.factory = factory
        self.adapter = adapter
        self.authority = authority
        self.control = control
        self.audit = audit
        self.now = now
        self.identifier = identifier
        self.revalidate_engineering = revalidate_engineering

    def prepare(self, db, actor, workspace, project, body, conversation_id=None):
        control = self.control(db, workspace)
        identity = LocalProcessIdentity.model_validate(body.model_dump())
        if not identity.working_dir.startswith(str(Path("lab").resolve())) and not identity.working_dir.startswith(str(Path("tests").resolve())):
            raise PermissionError("Execution must target a reviewed disposable workspace.")
        deadline = self.now() + 300
        proposal = LocalProcessProposal(
            identity=identity, actor_id=actor.user_id, policy_revision=control["revision"], deadline=deadline,
        )
        row = self._add_operation(db, workspace, project, actor, proposal, conversation_id, "PENDING")
        return self.details(row)

    def _add_operation(self, db, workspace, project, actor, proposal, conversation_id, status):
        from foundation.store import ConnectorOperation

        row = ConnectorOperation(
            id=self.identifier(), workspace_id=workspace, project_id=project, connector_id=PROVIDER,
            instance_id="", capability_id=LAUNCH, actor_id=actor.user_id, operation_digest=proposal.digest(),
            idempotency_key=sha256(f"{LAUNCH}:{proposal.identity.source_digest}:{proposal.identity.port}".encode()).hexdigest(),
            payload_json=json.dumps({"proposal": proposal.model_dump(mode="json"), "conversation_id": conversation_id}),
            status=status, deadline=proposal.deadline, created_at=self.now(), updated_at=self.now(),
        )
        db.add(row)
        db.commit()
        return row

    def operation(self, db, actor, workspace, project, operation_id):
        from foundation.store import ConnectorOperation

        row = db.get(ConnectorOperation, operation_id, populate_existing=True)
        if row is None or (row.workspace_id, row.project_id, row.actor_id, row.capability_id) != (
            workspace, project, actor.user_id, LAUNCH,
        ):
            from fastapi import HTTPException
            raise HTTPException(404, "Local deployment operation not found.")
        return row

    @staticmethod
    def proposal(row):
        return LocalProcessProposal.model_validate(json.loads(row.payload_json)["proposal"])

    @staticmethod
    def details(row):
        return {"operation_id": row.id, "status": row.status, "digest": row.operation_digest,
                "proposal": json.loads(row.payload_json)["proposal"], "receipt": json.loads(row.result_json or "{}")}

    def approve(self, db, actor, workspace, project, operation_id, approval):
        from sqlalchemy import update

        row = self.operation(db, actor, workspace, project, operation_id)
        proposal = self.proposal(row)
        if approval != proposal.digest():
            from fastapi import HTTPException
            raise HTTPException(403, "The approval digest does not match the exact proposal.")
        changed = db.execute(update(row.__class__).where(
            row.__class__.id == row.id, row.__class__.status == "PENDING",
            row.__class__.operation_digest == approval, row.__class__.deadline > self.now(),
        ).values(status="QUEUED", updated_at=self.now()))
        if not changed.rowcount:
            from fastapi import HTTPException
            raise HTTPException(409, "The proposal is no longer pending.")
        self.audit(db, workspace, actor.user_id, LAUNCH + ".approve", row.id, "allowed", approval[:16])
        db.commit()
        return self.details(row)

    def pending(self, worker_id, *, reconcile=False):
        from sqlalchemy import select

        from foundation.store import ConnectorOperation

        with self.factory() as db:
            states = ("DISPATCH_INTENT", "OBSERVING", "RECONCILIATION_REQUIRED") if reconcile else ("QUEUED",)
            rows = db.scalars(select(ConnectorOperation).where(
                ConnectorOperation.capability_id == LAUNCH, ConnectorOperation.status.in_(states),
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

    def run(self, operation_id, worker_id, *, reconcile=False):
        from foundation.store import ConnectorOperation
        from foundation.worker_authority import worker_actor

        with self.factory() as db:
            row = db.get(ConnectorOperation, operation_id)
            if row is None or row.capability_id != LAUNCH:
                raise LookupError("Local deployment operation not found.")
            actor = worker_actor(row.actor_id, row.workspace_id, row.id)
            if reconcile:
                return self.reconcile(db, row, actor)
            if row.status != "QUEUED":
                return self.details(row)
            return self.dispatch(db, row, actor, worker_id)

    def _verify_source(self, identity: LocalProcessIdentity) -> None:
        from hashlib import sha256
        app_file = Path(identity.working_dir) / "app.py"
        if not app_file.is_file():
            raise PermissionError("The reviewed source snapshot is unavailable.")
        current = sha256(app_file.read_text(encoding="utf-8").encode()).hexdigest()
        if current != identity.source_digest:
            raise PermissionError("The reviewed source changed after approval.")

    def dispatch(self, db, row, actor, worker_id):
        from sqlalchemy import update

        proposal = self.proposal(row)
        self.control(db, proposal.identity.workspace_id)
        self._verify_source(proposal.identity)
        if self.revalidate_engineering is not None:
            self.revalidate_engineering(proposal.identity)
        receipt = {"worker_id": worker_id, "lease_expires_at": self.now() + 90, "provider_accepted": False}
        claimed = db.execute(update(row.__class__).where(
            row.__class__.id == row.id, row.__class__.status == "QUEUED",
            row.__class__.operation_digest == proposal.digest(), row.__class__.deadline > self.now(),
        ).values(status="DISPATCH_INTENT", result_json=json.dumps(receipt), updated_at=self.now()))
        if not claimed.rowcount:
            db.rollback()
            return self.details(row)
        db.commit()
        try:
            launched = self.adapter.launch(proposal.identity)
        except Exception:
            self.save(db, row, "RECONCILIATION_REQUIRED", {**receipt, "next_probe_at": self.now() + 5})
            return self.details(row)
        stamp = self.now()
        checkpoint = LocalProcessCheckpoint(
            identity=proposal.identity, pid=launched["pid"], creation=launched.get("creation"),
            launch_deadline=stamp + 120, next_probe_at=stamp + 2,
        )
        self.save(db, row, "OBSERVING", {
            "provider_accepted": True, "pid": launched["pid"], "port": proposal.identity.port,
            "creation": launched.get("creation"),
            "next_probe_at": checkpoint.next_probe_at, "checkpoint": checkpoint.model_dump(mode="json"),
        })
        return self.details(row)

    def reconcile(self, db, row, actor):
        receipt = json.loads(row.result_json)
        stamp = self.now()
        if row.status not in {"DISPATCH_INTENT", "OBSERVING", "RECONCILIATION_REQUIRED"} or (
            max(receipt.get("lease_expires_at", 0), receipt.get("next_probe_at", 0)) > stamp
        ):
            return self.details(row)
        proposal = self.proposal(row)
        self.control(db, proposal.identity.workspace_id)
        stored = receipt.get("checkpoint")
        checkpoint = LocalProcessCheckpoint.model_validate_json(json.dumps(stored)) if stored else (
            LocalProcessCheckpoint(identity=proposal.identity, launch_deadline=stamp + 120, next_probe_at=stamp)
        )
        try:
            observed = self.adapter.health(proposal.identity)
        except Exception:
            observed = {"status": None, "marker": False, "body": ""}
        marker = bool(observed["marker"]) and observed["status"] == 200
        verified = marker and checkpoint.pid is not None
        if not verified and stamp >= checkpoint.launch_deadline:
            self.save(db, row, "RECONCILIATION_REQUIRED", {
                **receipt, "next_probe_at": stamp + 10, "health_status": observed["status"],
                "observed_marker": marker, "attribution": "UNRESOLVED",
            })
            return self.details(row)
        status = "VERIFIED" if verified else "OBSERVING"
        self.save(db, row, status, {
            **receipt, "provider_accepted": True, "pid": checkpoint.pid, "port": proposal.identity.port,
            "next_probe_at": stamp + 5, "health_status": observed["status"], "observed_marker": marker,
            "health_body": observed["body"],
            "attribution": "STATE_OBSERVED_ATTRIBUTION_UNKNOWN" if verified else "UNRESOLVED",
        }, release=verified)
        return self.details(row)

    def cleanup(self, db, actor, workspace, project, operation_id):
        row = self.operation(db, actor, workspace, project, operation_id)
        receipt = json.loads(row.result_json)
        pid = receipt.get("pid")
        if not pid:
            return {"operation_id": row.id, "terminated": True, "note": "no process to clean up"}
        result = self.adapter.terminate(int(pid), expected_creation=receipt.get("creation"))
        self.audit(db, workspace, actor.user_id, LAUNCH + ".cleanup", row.id, "allowed", f"pid {pid}")
        db.commit()
        return {"operation_id": row.id, **result}

    def save(self, db, row, status, receipt, *, release=False):
        from sqlalchemy import update

        db.execute(update(row.__class__).where(
            row.__class__.id == row.id, row.__class__.status == row.status,
            row.__class__.result_json == row.result_json,
        ).values(status=status, result_json=json.dumps(receipt), updated_at=self.now()))
        db.commit()


class LocalDeploymentAuthority:
    """Operator-supplied review authority for local process deployment."""

    def __init__(self, *, worker_id, reviewed_workspace, pricing):
        self.worker_id = worker_id
        self.reviewed_workspace = reviewed_workspace
        self.pricing = pricing
