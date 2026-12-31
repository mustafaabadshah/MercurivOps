"""Run-scoped PostgreSQL admission and conservative model usage accounting.

Token capacity is estimated before a request and provider-reported after it.
Unknown consumption keeps its reservation. Monetary figures are configured
estimates only; actual provider billing is not available from this protocol.
"""
import hashlib
import json
import secrets
import time
from contextlib import contextmanager

import psycopg
from sqlalchemy import select

from foundation.authorization import current_membership
from foundation.github import safe_text
from foundation.store import AgentRun, GraphRunEvent, GraphThread, ModelReservation, RunAllowance, UsageEvent

OUTPUT_LIMIT = 4096
LONG_OUTPUT_LIMIT = 16384  # the second try, when the first ended at its limit before the answer was written
# The single source of per-run operation limits: TurnBudget reads these too.
DEFAULT_LIMITS = {"version": "p2-2", "model_calls": 24, "tool_calls": 36, "delegations": 4,
                  "capacity_units": 512000, "wall_seconds": 900, "money_limit_micros": None,
                  "pricing": None, "managed_paid_access": False}


class AllowanceExceeded(RuntimeError):
    pass


def initialize_allowance(db, root_id):
    db.add(RunAllowance(root_run_id=root_id, limits_json=json.dumps(DEFAULT_LIMITS),
                        deadline_at=int(time.time()) + DEFAULT_LIMITS["wall_seconds"]))


def estimated_cost(limits, input_units, output_units):
    price = limits.get("pricing")
    if not price:
        if limits.get("money_limit_micros") is not None:
            raise AllowanceExceeded("A monetary estimate cap requires configured versioned pricing; paid managed access is disabled.")
        return 0
    if not price.get("version") or not all(isinstance(price.get(key), int) and not isinstance(price[key], bool) and price[key] >= 0
        for key in ("input_micros_per_million", "output_micros_per_million")):
        raise AllowanceExceeded("Configured model pricing is invalid.")
    # Integer arithmetic preserves conservative rounding and does not invent prices.
    amount = input_units * price["input_micros_per_million"] + output_units * price["output_micros_per_million"]
    return (amount + 999999) // 1000000


def describe_allowance(row):
    limits = json.loads(row.limits_json)
    return {"state": row.state, "model_calls": row.model_calls, "tool_calls": row.tool_calls, "delegations": row.delegations,
            "remaining_model_calls": max(0, limits["model_calls"] - row.model_calls),
            "remaining_tool_calls": max(0, limits["tool_calls"] - row.tool_calls),
            "remaining_delegations": max(0, limits["delegations"] - row.delegations),
            "consumed_reported_tokens": row.consumed_units, "reserved_capacity_units": row.reserved_units,
            "remaining_capacity_units": max(0, limits["capacity_units"] - row.consumed_units - row.reserved_units),
            "estimated_cost_micros": row.estimated_cost_micros if limits.get("pricing") else None,
            "reserved_estimated_cost_micros": row.reserved_cost_micros if limits.get("pricing") else None,
            "cost_status": "ESTIMATE_NOT_PROVIDER_BILLING" if limits.get("pricing") else "NOT_CONFIGURED",
            "pricing_version": (limits.get("pricing") or {}).get("version"), "actual_billing": "NOT_AVAILABLE",
            "deadline_at": row.deadline_at, "policy_version": limits["version"], "managed_paid_access": False}


class DurableAllowance:
    def __init__(self, factory, root_id, attempt_id, *, thread_id=None, generation=None, expected_role=None):
        self.factory, self.root_id, self.attempt_id = factory, root_id, attempt_id
        self.thread_id, self.generation, self.expected_role = thread_id, generation, expected_role
        self.deadline_checked_at = 0.0
        self.deadline_value = 0

    @contextmanager
    def locked(self, *, admission=True):
        with self.factory.begin() as db:
            # Same lock ordering for tools, reservations, cancellation and settlement.
            thread = db.scalar(select(GraphThread).where(GraphThread.id == self.thread_id).with_for_update()) if self.thread_id else None
            attempt = db.scalar(select(AgentRun).where(AgentRun.id == self.attempt_id).with_for_update())
            root = db.get(AgentRun, self.root_id)
            if not attempt or not root or (root.workspace_id, root.user_id) != (attempt.workspace_id, attempt.user_id):
                raise AllowanceExceeded("Run allowance ownership is unavailable.")
            if self.thread_id and (not thread or (thread.active_run_id, thread.generation, thread.allowance_run_id) != (
                self.attempt_id, self.generation, self.root_id,
            )):
                raise AllowanceExceeded("Run allowance generation is stale.")
            row = db.scalar(select(RunAllowance).where(RunAllowance.root_run_id == self.root_id).with_for_update())
            if row is None:
                raise AllowanceExceeded("Run allowance is unavailable; review is required.")
            if attempt.allowance_root_id != self.root_id or attempt.status != "ACTIVE":
                raise AllowanceExceeded("Run allowance attempt is no longer active.")
            if admission:
                member = current_membership(db, attempt.user_id, attempt.workspace_id)
                if (not member or (self.expected_role and member.role != self.expected_role) or attempt.cancel_requested):
                    raise AllowanceExceeded("Current run authority is unavailable.")
                if row.state != "ACTIVE" or row.deadline_at <= int(time.time()):
                    raise AllowanceExceeded("Whole-run allowance or elapsed-time limit reached.")
            yield db, row, attempt

    def reserve(self, input_capacity, identity, output_limit=OUTPUT_LIMIT):
        if not isinstance(input_capacity, int) or input_capacity < 0:
            raise AllowanceExceeded("Invalid bounded request capacity.")
        with self.locked() as (db, row, _attempt):
            limits = json.loads(row.limits_json)
            identity = {key: value for key, value in identity.items() if key in {
                "requested_provider", "requested_model", "effective_provider", "effective_model", "protocol"}}
            if any(value is not None and (not isinstance(value, str) or len(value) > 200 or not safe_text(value)) for value in identity.values()):
                raise AllowanceExceeded("Invalid model identity for usage accounting.")
            price = limits.get("pricing")
            if price and (price.get("provider"), price.get("model")) != (identity.get("effective_provider"), identity.get("effective_model")):
                raise AllowanceExceeded("Configured pricing does not cover this effective model.")
            capacity = input_capacity + output_limit
            money = estimated_cost(limits, input_capacity, output_limit)
            if (row.model_calls >= limits["model_calls"]
                    or row.consumed_units + row.reserved_units + capacity > limits["capacity_units"]
                    or (limits.get("money_limit_micros") is not None and
                        row.estimated_cost_micros + row.reserved_cost_micros + money > limits["money_limit_micros"])):
                raise AllowanceExceeded("Whole-run model allowance exhausted; resume cannot reset it.")
            reservation = secrets.token_hex(16)
            row.model_calls += 1
            row.reserved_units += capacity
            row.reserved_cost_micros += money
            db.add(ModelReservation(id=reservation, root_run_id=self.root_id, attempt_id=self.attempt_id,
                generation=self.generation, state="RESERVED", capacity_units=capacity, capacity_cost_micros=money,
                actual_input=None, actual_output=None, identity_json=json.dumps(identity), created_at=int(time.time())))
            return reservation

    def settle(self, reservation_id, usage=None):
        # A duplicate must be harmless even after the attempt generation changed.
        with self.factory() as check:
            saved = check.get(ModelReservation, reservation_id)
            if saved and saved.root_run_id == self.root_id and saved.attempt_id == self.attempt_id and saved.state == "SETTLED":
                return "SETTLED"
        with self.locked(admission=False) as (db, row, attempt):
            saved = db.get(ModelReservation, reservation_id)
            if not saved or (saved.root_run_id, saved.attempt_id, saved.generation) != (self.root_id, self.attempt_id, self.generation):
                raise AllowanceExceeded("Reservation is outside the current execution.")
            if saved.state in {"SETTLED", "OVERRUN"}:
                return saved.state
            valid = isinstance(usage, dict) and all(isinstance(usage.get(key), int) and not isinstance(usage[key], bool)
                and usage[key] >= 0 for key in ("input_tokens", "output_tokens"))
            if not valid:
                saved.state = "UNCERTAIN"
                return saved.state
            consumed = usage["input_tokens"] + usage["output_tokens"]
            row.reserved_units -= saved.capacity_units
            row.reserved_cost_micros -= saved.capacity_cost_micros
            row.consumed_units += consumed
            cost = estimated_cost(json.loads(row.limits_json), usage["input_tokens"], usage["output_tokens"])
            row.estimated_cost_micros += cost
            saved.actual_input, saved.actual_output = usage["input_tokens"], usage["output_tokens"]
            saved.state = "SETTLED" if consumed <= saved.capacity_units and cost <= saved.capacity_cost_micros else "OVERRUN"
            if saved.state == "OVERRUN":
                row.state = "EXHAUSTED"
            db.add(UsageEvent(workspace_id=attempt.workspace_id, category="model_usage_reported", units=consumed,
                detail=json.dumps({"root_run_id": self.root_id, "reservation_id": reservation_id, "source": "provider_reported_not_billing"}),
                recorded_at=int(time.time())))
            return saved.state

    def charge_tool(self, *, delegate=False):
        with self.locked() as (_db, row, _attempt):
            limits = json.loads(row.limits_json)
            if row.tool_calls >= limits["tool_calls"] or (delegate and row.delegations >= limits["delegations"]):
                raise AllowanceExceeded("Whole-run tool or delegation allowance exhausted.")
            row.tool_calls += 1
            row.delegations += int(delegate)

    def snapshot(self):
        with self.locked() as (_db, row, _attempt):
            return describe_allowance(row)

    def check_deadline(self):
        now = time.monotonic()
        if now - self.deadline_checked_at >= .25:
            with self.factory() as db:
                row = db.get(RunAllowance, self.root_id)
                self.deadline_value = row.deadline_at if row else 0
            self.deadline_checked_at = now
        if self.deadline_value <= int(time.time()):
            raise AllowanceExceeded("Whole-run elapsed-time limit reached.")


def request_capacity(request):
    from langchain_core.messages import messages_to_dict
    from langchain_core.utils.function_calling import convert_to_openai_tool

    content = {"messages": messages_to_dict(request.messages),
               "system": request.system_message.content if request.system_message else "",
               "tools": [convert_to_openai_tool(item) for item in request.tools]}
    # Reserve headroom for the bounded native skill/prompt middleware which runs
    # after this admission hook. This remains an estimate, not tokenization.
    return len(json.dumps(content, ensure_ascii=False, default=str).encode("utf-8")) + 16384


class DirectExecution:
    """Use existing AgentRun records for direct chat; no second run lifecycle."""
    def __init__(self, factory, control, *, workspace_id, user_id, conversation_id, role, durable, postgres_dsn=None):
        self.factory, self.run_id = factory, control.run_id
        self.deadline = time.monotonic() + 90
        if durable and not postgres_dsn:
            raise AllowanceExceeded("Durable direct execution requires PostgreSQL coordination.")
        self.connection = None
        try:
            self.connection = psycopg.connect(postgres_dsn, autocommit=True, connect_timeout=5) if postgres_dsn else None
            if self.connection:
                key = int.from_bytes(hashlib.sha256(("direct:" + self.run_id).encode()).digest()[:8], "big", signed=True)
                if not self.connection.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]:
                    raise AllowanceExceeded("This direct run is already active.")
            self._create_record(factory, workspace_id, user_id, conversation_id, role, durable)
        except BaseException:
            self.close()
            raise
        self.allowance = DurableAllowance(factory, self.run_id, self.run_id, expected_role=role) if durable else None
        control.persist = self.append_event
        control.cancel_check = self.cancellation_requested

    def _create_record(self, factory, workspace_id, user_id, conversation_id, role, durable):
        with factory.begin() as db:
            member = current_membership(db, user_id, workspace_id)
            if not member or member.role != role:
                raise PermissionError("Run access is unavailable.")
            db.add(AgentRun(id=self.run_id, workspace_id=workspace_id, user_id=user_id, conversation_id=conversation_id,
                use_case_id="DX-01", agent_role="assistant", autonomy_level="L0", status="ACTIVE",
                summary="direct model active", created_at=int(time.time()), allowance_root_id=self.run_id if durable else None))
            db.flush()
            if durable:
                initialize_allowance(db, self.run_id)

    def cancellation_requested(self):
        if self.connection:
            self.connection.execute("SELECT 1")
        with self.factory() as db:
            row = db.get(AgentRun, self.run_id)
            return not row or row.cancel_requested or row.status != "ACTIVE"

    def check_deadline(self):
        if time.monotonic() >= self.deadline:
            raise AllowanceExceeded("Direct response execution-time limit reached.")
        if self.allowance:
            self.allowance.check_deadline()

    def close(self):
        if self.connection:
            self.connection.close()

    def append_event(self, event):
        with self.factory.begin() as db:
            db.add(GraphRunEvent(run_id=self.run_id, sequence=event["sequence"], kind=event["type"],
                                 timestamp_ms=event["timestamp_ms"], payload_json=json.dumps(event["payload"])))

    def finish(self, db, status, answer=None):
        row = db.scalar(select(AgentRun).where(AgentRun.id == self.run_id).with_for_update())
        if row is None or row.status != "ACTIVE":
            raise AllowanceExceeded("The direct attempt is no longer active.")
        row.status = status
        row.summary = "direct model " + status.lower()
        row.result_json = json.dumps({"answer": answer}) if answer is not None else None
