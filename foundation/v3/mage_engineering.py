"""Governed Mage OSS connector — verified read capabilities with the errors-in-200 envelope check.

Verified against https://docs.mage.ai/extensibility/api-reference/overview:
- GET /api/pipelines (pipeline discovery)
- POST /api/sessions (session init; only when REQUIRE_USER_AUTHENTICATION)
- api_key via query parameter; oauth_token via cookie or OAUTH-TOKEN header
- ALL responses return HTTP 200; errors live under the JSON "error" key.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable

import httpx
from pydantic import Field

from foundation.v3.connector_contract import ConnectorDefinition, Contract, OperationContract, RegisteredOperation

PROVIDER = "mage"
API_SERVER = r"^https://[a-z0-9.-]+(:[0-9]{1,5})?$"
LIST_PIPELINES = "mage.pipeline.list"
INSPECT_PIPELINE = "mage.pipeline.inspect"
LIST_RUNS = "mage.pipeline.runs.list"


class MageApiError(RuntimeError):
    """A Mage application-level error returned inside an HTTP 200 response."""


class MageIdentity(Contract):
    api_server: str = Field(pattern=API_SERVER, max_length=256)
    api_key_ref: str = Field(min_length=1, max_length=128)


class MageInspectRequest(Contract):
    pipeline_uuid: str = Field(pattern=r"^[0-9A-Za-z_-]{1,64}$")


class MageListRequest(Contract):
    limit: int = Field(default=50, ge=1, le=100)


class MagePipelineEvidence(Contract):
    uuid: str | None = None
    name: str | None = None
    pipeline_type: str | None = None
    block_count: int | None = None
    content_digest: str | None = None


class MageRunEvidence(Contract):
    pipeline_run_id: str | None = None
    pipeline_uuid: str | None = None
    status: str | None = None


class MageTriggerResult(Contract):
    accepted: bool
    pipeline_run_id: str | None = None


class MageScheduleEvidence(Contract):
    schedule_id: str | None = None
    pipeline_uuid: str | None = None
    name: str | None = None


class MageAdapter:
    """Mage REST adapter; API key resolved via broker; never returns raw credentials."""

    supports_authoritative_absence = False
    supports_idempotency = False

    def __init__(self, credentials: Callable[[str, MageIdentity], str], *, transport: httpx.BaseTransport | None = None):
        self.credentials = credentials
        self.transport = transport

    def _api_key(self, connection_id, identity):
        key = self.credentials(connection_id, identity)
        if not isinstance(key, str) or not 1 <= len(key) <= 512:
            raise PermissionError("No reviewed Mage API key is configured for this connection.")
        return key

    def _send(self, method, connection_id, identity, path, *, params=None, json_body=None, max_bytes=131072):
        key = self._api_key(connection_id, identity)
        query = dict(params or {})
        query["api_key"] = key
        with httpx.Client(transport=self.transport, timeout=10.0, trust_env=False, follow_redirects=False) as client:
            with client.stream(method, identity.api_server + path, params=query, json=json_body) as response:
                body = bytearray()
                for part in response.iter_bytes(chunk_size=8192):
                    body.extend(part)
                    if len(body) > max_bytes:
                        raise ValueError("Mage response exceeds the reviewed size limit.")
                if response.status_code != 200:
                    raise PermissionError(f"Mage returned HTTP {response.status_code}.")
                try:
                    parsed = json.loads(body) if body else {}
                except ValueError:
                    raise MageApiError("Mage returned a malformed (non-JSON) response.") from None
                if not isinstance(parsed, dict):
                    raise MageApiError("Mage returned an unsupported response shape.")
                error = parsed.get("error")
                if error:
                    raise MageApiError(f"Mage API error {error.get('code')}: {error.get('message')}")
                return parsed

    def list_pipelines(self, connection_id, identity) -> tuple[MagePipelineEvidence, ...]:
        body = self._send("GET", connection_id, identity, "/api/pipelines")
        pipelines = body.get("pipelines")
        if not isinstance(pipelines, list):
            raise MageApiError("Mage /api/pipelines did not return a pipelines array.")
        evidence = []
        for item in pipelines[:100]:
            if not isinstance(item, dict):
                continue
            evidence.append(MagePipelineEvidence(
                uuid=item.get("uuid"), name=item.get("name"), pipeline_type=item.get("type"),
                block_count=len(item.get("blocks", [])) if isinstance(item.get("blocks"), list) else None,
            ))
        return tuple(evidence)

    def inspect_pipeline(self, connection_id, identity, pipeline_uuid) -> MagePipelineEvidence:
        if not re.fullmatch(r"^[0-9A-Za-z_-]{1,64}$", pipeline_uuid):
            raise ValueError("Invalid Mage pipeline identifier.")
        body = self._send("GET", connection_id, identity, f"/api/pipelines/{pipeline_uuid}")
        pipeline = body.get("pipeline")
        if not isinstance(pipeline, dict):
            raise MageApiError("Mage did not return the exact pipeline.")
        blocks = pipeline.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            raise MageApiError("Mage pipeline response lacks material block content; content identity cannot be established.")
        material = {key: pipeline.get(key) for key in ("uuid", "name", "type", "blocks")}
        content_digest = hashlib.sha256(
            json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return MagePipelineEvidence(
            uuid=pipeline.get("uuid"), name=pipeline.get("name"), pipeline_type=pipeline.get("type"),
            block_count=len(blocks), content_digest=content_digest,
        )

    def pipeline_runs(self, connection_id, identity, pipeline_uuid) -> tuple[MageRunEvidence, ...]:
        if not re.fullmatch(r"^[0-9A-Za-z_-]{1,64}$", pipeline_uuid):
            raise ValueError("Invalid Mage pipeline identifier.")
        body = self._send("GET", connection_id, identity, "/api/pipeline_runs", params={"pipeline_uuid": pipeline_uuid})
        runs = body.get("pipeline_runs")
        if not isinstance(runs, list):
            raise MageApiError("Mage /api/pipeline_runs did not return a pipeline_runs array.")
        return tuple(MageRunEvidence(pipeline_run_id=str(item.get("id")) if item.get("id") is not None else None,
                                     status=item.get("status"))
                     for item in runs[:50] if isinstance(item, dict))

    def inspect_schedule(self, connection_id, identity, schedule_id) -> str:
        if not re.fullmatch(r"^[0-9]{1,20}$", schedule_id):
            raise ValueError("Invalid Mage schedule identifier.")
        body = self._send("GET", connection_id, identity, f"/api/pipeline_schedules/{schedule_id}")
        schedule = body.get("pipeline_schedule")
        if not isinstance(schedule, dict):
            raise MageApiError("Mage did not return the exact pipeline schedule.")
        pipeline_uuid = schedule.get("pipeline_uuid") or (
            schedule.get("pipeline", {}).get("uuid") if isinstance(schedule.get("pipeline"), dict) else None
        )
        if not isinstance(pipeline_uuid, str) or not re.fullmatch(r"^[0-9A-Za-z_-]{1,64}$", pipeline_uuid):
            raise MageApiError("Mage schedule is not bound to a valid pipeline.")
        return pipeline_uuid

    def trigger_pipeline_run(self, connection_id, identity, schedule_id, token, *, variables=None) -> MageTriggerResult:
        if not re.fullmatch(r"^[0-9]{1,20}$", schedule_id):
            raise ValueError("Invalid Mage schedule identifier.")
        if not isinstance(token, str) or not 1 <= len(token) <= 256:
            raise PermissionError("No reviewed Mage API trigger token is available.")
        body = {"pipeline_run": {"variables": dict(variables or {})}}
        response = self._send("POST", connection_id, identity, f"/api/pipeline_schedules/{schedule_id}/pipeline_runs/{token}", json_body=body)
        run = response.get("pipeline_run")
        run_id = str(run.get("id")) if isinstance(run, dict) and run.get("id") is not None else None
        return MageTriggerResult(accepted=True, pipeline_run_id=run_id)


def register_mage(registry):
    definition = ConnectorDefinition(
        connector_id=PROVIDER, version="1.0.0", name="Mage pipeline inspection", technology="mage",
        provider=PROVIDER, category="dataops", mechanism="native_api",
        description="Inspect an authorized Mage OSS pipeline and its run evidence.",
        environments=("provider",), authentication_methods=("mage_api_key",),
        minimum_compatibility="Mage OSS API", maturity="T3", trust="first_party",
    )

    def list_handler(arguments, context):
        adapter, connection_id, identity = context
        return adapter.list_pipelines(connection_id, identity)

    def inspect_handler(arguments, context):
        adapter, connection_id, identity = context
        return adapter.inspect_pipeline(connection_id, identity, arguments.pipeline_uuid)

    def runs_handler(arguments, context):
        adapter, connection_id, identity = context
        return adapter.pipeline_runs(connection_id, identity, arguments.pipeline_uuid)

    list_op = RegisteredOperation(
        OperationContract(
            capability_id=LIST_PIPELINES, connector_id=PROVIDER, name="List Mage pipelines", environment="provider",
            required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=30, max_response_bytes=8192,
            verification="Mage errors-in-200 envelope rejected", maturity="T3",
        ), MageListRequest, MagePipelineEvidence, list_handler,
    )
    inspect_op = RegisteredOperation(
        OperationContract(
            capability_id=INSPECT_PIPELINE, connector_id=PROVIDER, name="Inspect a Mage pipeline", environment="provider",
            required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=30, max_response_bytes=8192,
            verification="Mage errors-in-200 envelope rejected", maturity="T3",
        ), MageInspectRequest, MagePipelineEvidence, inspect_handler,
    )
    runs_op = RegisteredOperation(
        OperationContract(
            capability_id=LIST_RUNS, connector_id=PROVIDER, name="List Mage pipeline runs", environment="provider",
            required_permissions=("project:read",), risk="R0", max_autonomy="L0", mutates_state=False,
            supports_dry_run=False, approval="none", idempotency="read_only", timeout_seconds=30, max_response_bytes=8192,
            verification="Mage errors-in-200 envelope rejected", maturity="T3",
        ), MageInspectRequest, MageRunEvidence, runs_handler,
    )
    registry.register(definition, (list_op, inspect_op, runs_op))
