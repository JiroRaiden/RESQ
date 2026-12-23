"""Durable, duplicate-safe writes to the TMS.

The Idempotency-Key header is only one layer. The TMS answers a repeated key with
the original result even when the payload changed, and records a second booking for
a new key. RESQ therefore also relies on its own journal, one unresolved write per
shipment (enforced by a unique index), state checks before each write, and reads
before any resend. Results that stay unclear go to a person.
"""

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
import unicodedata
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Literal
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.config import Settings
from app.crypto import Cipher
from app.db import Database, add_event, utcnow
from app.tenants import TMSGateway
from app.tms_client import (Priority, TMSAmbiguousWrite, TMSClient, TMSError, TMSRejected,
                            TMSUnavailable)

log = logging.getLogger("resq.operations")
IST = ZoneInfo("Asia/Kolkata")
BOOKING_WINDOW_DAYS = 3
SUNDAY = 6


class Action(StrEnum):
    REATTEMPT = "reattempt"
    ADDRESS = "address"
    PREPAID = "payment-mode"
    RTO = "rto"
    OPT_OUT = "opt-out"


class State(StrEnum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    UNKNOWN = "UNKNOWN"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    RECONCILED = "RECONCILED"
    ESCALATED = "ESCALATED"


UNRESOLVED = (State.PENDING, State.IN_PROGRESS, State.UNKNOWN, State.ESCALATED)
_UNRESOLVED_SQL = "state IN ('PENDING','IN_PROGRESS','UNKNOWN','ESCALATED')"


class Outcome(StrEnum):
    CONFIRMED = "CONFIRMED"  # the TMS holds exactly what was asked for
    REFUSED = "REFUSED"      # definitely not applied
    BLOCKED = "BLOCKED"      # nothing sent: an earlier write is still unresolved
    UNCLEAR = "UNCLEAR"      # may have been applied; a person must check


@dataclass(frozen=True)
class OperationResult:
    outcome: Outcome
    code: str | None = None
    operation_id: str | None = None
    state: State | None = None
    shipment: dict | None = None

    @property
    def confirmed(self) -> bool:
        """The only condition under which a customer may be told it is done."""
        return self.outcome is Outcome.CONFIRMED


# Payloads

class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("*", mode="before")
    @classmethod
    def _normalise(cls, value):
        return " ".join(unicodedata.normalize("NFC", value).split()) \
            if isinstance(value, str) else value


class ReattemptPayload(_Payload):
    date: date
    slot: Literal["morning", "afternoon", "evening"]


class AddressPayload(_Payload):
    line1: str = Field(min_length=5, max_length=200)
    landmark: str | None = Field(None, max_length=120)
    city: str = Field(min_length=2, max_length=60)
    pincode: str = Field(pattern=r"^[1-9][0-9]{5}$")


class PrepaidPayload(_Payload):
    mode: Literal["prepaid"] = "prepaid"


class EmptyPayload(_Payload):
    pass


PAYLOADS: dict[Action, type[_Payload]] = {
    Action.REATTEMPT: ReattemptPayload, Action.ADDRESS: AddressPayload,
    Action.PREPAID: PrepaidPayload, Action.RTO: EmptyPayload, Action.OPT_OUT: EmptyPayload,
}


def canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(awb: str, action: Action, payload: dict) -> str:
    return hashlib.sha256(f"{awb}{action.value}{canonical(payload)}".encode()).hexdigest()


def idempotency_key(tenant_id: str, request_fingerprint: str, sequence: int) -> str:
    """Resends reuse the key. A new customer confirmation gets a new sequence."""
    return hashlib.sha256(f"{tenant_id}{request_fingerprint}{sequence}".encode()).hexdigest()


def booking_date_error(day: date, today: date) -> str | None:
    if not today <= day <= today + timedelta(days=BOOKING_WINDOW_DAYS):
        return "DATE_OUT_OF_WINDOW"
    return "DATE_IS_SUNDAY" if day.weekday() == SUNDAY else None


# Comparing intent with the TMS

def is_applied(action: Action, payload: dict, shipment: dict) -> bool:
    if action is Action.REATTEMPT:
        booked = shipment.get("next_attempt") or {}
        return (shipment.get("status") == "REATTEMPT_SCHEDULED"
                and booked.get("date") == payload["date"] and booked.get("slot") == payload["slot"])
    if action is Action.ADDRESS:
        address = shipment.get("address") or {}
        return all((address.get(k) or None) == (payload[k] or None)
                   for k in ("line1", "landmark", "city", "pincode"))
    if action is Action.PREPAID:
        return shipment.get("payment_mode") in ("PREPAID_PENDING", "PREPAID")
    if action is Action.RTO:
        return shipment.get("status") == "RTO_CONFIRMED"
    return shipment.get("opted_out") is True


def refusal(action: Action, shipment: dict, allow_rebooking: bool) -> str | None:
    """Checks the TMS does not make itself, such as a re-attempt after a return."""
    if action is Action.OPT_OUT:
        return None
    if shipment.get("opted_out"):
        return "OPTED_OUT"
    status = shipment.get("status")
    if status == "RTO_CONFIRMED":
        return "ALREADY_RETURNED"
    if status not in ("NDR", "REATTEMPT_SCHEDULED"):
        return "UNSUPPORTED_STATUS"
    if action is Action.REATTEMPT and status == "REATTEMPT_SCHEDULED" and not allow_rebooking:
        return "ALREADY_BOOKED"
    return None


class _LeaseLost(Exception):
    pass


class OperationService:
    def __init__(self, db: Database, cipher: Cipher, gateway: TMSGateway, settings: Settings, *,
                 today: Callable[[], date] = lambda: datetime.now(IST).date(),
                 now: Callable[[], float] = time.time, sleep: Callable = asyncio.sleep):
        self._db, self._cipher, self._gateway, self._settings = db, cipher, gateway, settings
        self._today, self._now, self._sleep = today, now, sleep
        self._owner = uuid.uuid4().hex
        self._locks: WeakValueDictionary[tuple, asyncio.Lock] = WeakValueDictionary()
        self._running: set[asyncio.Task] = set()

    async def execute(self, tenant_id: str, awb: str, action: Action, payload: dict | None = None,
                      *, conversation_id: str | None = None,
                      actor: str = "agent") -> OperationResult:
        """Apply one confirmed customer decision at most once."""
        action = Action(action)
        try:
            clean = PAYLOADS[action].model_validate(payload or {}).model_dump(mode="json")
        except ValidationError:  # its message would contain the customer's input
            return OperationResult(Outcome.REFUSED, "INVALID_PAYLOAD")
        if code := self._date_error(action, clean):
            return OperationResult(Outcome.REFUSED, code)
        # A caller that disconnects must not interrupt a write half way.
        return await self._protect(
            self._execute(tenant_id, awb, action, clean, conversation_id, actor))

    async def recover(self) -> list[OperationResult]:
        """Finish writes left behind by a crash. Safe to run repeatedly."""
        rows = self._db.all(
            "SELECT * FROM tms_operations WHERE state IN ('PENDING','IN_PROGRESS','UNKNOWN')"
            " AND lease_until < ? ORDER BY created_at", (self._now(),))
        results = []
        for row in rows:
            try:
                results.append(await self._protect(self._recover_one(row)))
            except Exception as exc:  # one bad row must not stop the others
                log.error("recovery failed operation=%s error=%s", row["id"], type(exc).__name__)
        return results

    async def resolve(self, operation_id: str, *, applied: bool, actor: str) -> OperationResult:
        """An operator settles an escalated write. The TMS state wins over the claim."""
        return await self._protect(self._resolve(operation_id, applied, actor))

    # Internals

    async def _protect(self, work) -> OperationResult:
        task = asyncio.create_task(work)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return await asyncio.shield(task)

    async def drain(self) -> None:
        """Let running writes finish during shutdown."""
        await asyncio.gather(*self._running, return_exceptions=True)

    def _lock(self, tenant_id: str, awb: str, action: Action) -> asyncio.Lock:
        key = (tenant_id, awb, _lane(action))
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    def _date_error(self, action: Action, payload: dict) -> str | None:
        if action is not Action.REATTEMPT:
            return None
        return booking_date_error(date.fromisoformat(payload["date"]), self._today())

    def _get(self, operation_id: str) -> sqlite3.Row:
        return self._db.one("SELECT * FROM tms_operations WHERE id=?", (operation_id,))

    def _unresolved(self, tenant_id: str, awb: str, action: Action) -> sqlite3.Row | None:
        return self._db.one(
            f"SELECT * FROM tms_operations WHERE tenant_id=? AND awb=? AND lane=?"
            f" AND {_UNRESOLVED_SQL}", (tenant_id, awb, _lane(action)))

    async def _execute(self, tenant_id, awb, action, payload, conversation_id,
                       actor) -> OperationResult:
        client = self._gateway.client(tenant_id)
        request = fingerprint(awb, action, payload)
        lock = self._lock(tenant_id, awb, action)
        async with lock:
            earlier = self._unresolved(tenant_id, awb, action)
            if earlier is not None:
                same = earlier["fingerprint"] == request
                settled = await self._settle(client, earlier, may_send=same)
                if same and settled.outcome is not Outcome.REFUSED:
                    return settled
                if self._unresolved(tenant_id, awb, action) is not None:
                    self._blocked_event(earlier, conversation_id, actor)
                    return OperationResult(Outcome.BLOCKED, "EARLIER_WRITE_UNRESOLVED",
                                           earlier["id"], State(self._get(earlier["id"])["state"]))

            shipment = None
            if action is not Action.OPT_OUT:  # a STOP does not wait for a read
                try:
                    shipment = await client.get_shipment(awb, fresh=True, priority=Priority.WRITE)
                except TMSError as exc:
                    return OperationResult(Outcome.REFUSED, exc.code)
                if not is_applied(action, payload, shipment) and (
                        code := refusal(action, shipment, self._settings.allow_rebooking)):
                    return OperationResult(Outcome.REFUSED, code, shipment=shipment)
            present = shipment is not None and is_applied(action, payload, shipment)
            try:
                op = self._create(tenant_id, awb, action, payload, request, conversation_id,
                                  actor, present)
            except sqlite3.IntegrityError:  # another process got here first
                return OperationResult(Outcome.BLOCKED, "EARLIER_WRITE_UNRESOLVED")
            if present:
                return self._result(op, shipment)
            return await self._drive(client, op, may_send=True, actor=actor)

    def _create(self, tenant_id, awb, action, payload, request, conversation_id, actor,
                present: bool) -> sqlite3.Row:
        operation_id = uuid.uuid4().hex
        now = utcnow()
        with self._db.transaction() as tx:
            sequence = tx.execute(
                "SELECT COUNT(*) FROM tms_operations WHERE tenant_id=? AND fingerprint=?",
                (tenant_id, request)).fetchone()[0]
            tx.execute(
                "INSERT INTO tms_operations (id, tenant_id, awb, lane, action, fingerprint,"
                " sequence, idempotency_key, payload_enc, state, code, lease_owner, lease_until,"
                " conversation_id, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (operation_id, tenant_id, awb, _lane(action), action, request, sequence,
                 idempotency_key(tenant_id, request, sequence), self._cipher.seal(payload),
                 State.RECONCILED if present else State.PENDING,
                 "ALREADY_PRESENT" if present else None, self._owner,
                 self._now() + self._settings.operation_lease_s, conversation_id, now, now))
            if present:
                for event in ("TMS_WRITE_RECONCILED", "TMS_WRITE_CONFIRMED"):
                    add_event(tx, tenant_id, awb, event, actor=actor, operation_id=operation_id,
                              conversation_id=conversation_id, via="already_present",
                              **_event_fields(action, payload))
        return self._get(operation_id)

    async def _recover_one(self, row: sqlite3.Row) -> OperationResult:
        client = self._gateway.client(row["tenant_id"])
        async with self._lock(row["tenant_id"], row["awb"], Action(row["action"])):
            return await self._settle(client, self._get(row["id"]), may_send=True)

    async def _settle(self, client: TMSClient, op: sqlite3.Row, *,
                      may_send: bool) -> OperationResult:
        """Bring an operation from an earlier call to a result."""
        if State(op["state"]) not in UNRESOLVED:
            return self._result(op)
        if not self._claim(op["id"]):
            return OperationResult(Outcome.BLOCKED, "IN_PROGRESS_ELSEWHERE", op["id"],
                                   State(op["state"]))
        action, payload = Action(op["action"]), self._cipher.open(op["payload_enc"])
        state = State(op["state"])
        if state is State.ESCALATED:
            # Never resent automatically, but a later read may settle it.
            if await self._read_verdict(client, op, action, payload) == "APPLIED":
                return self._finish(op, State.RECONCILED, None, via="later_read")
            self._release(op["id"])
            return self._result(self._get(op["id"]))
        if state is State.PENDING:
            if not may_send:
                return self._finish(op, State.FAILED, "SUPERSEDED")
            if action is not Action.OPT_OUT:
                try:
                    shipment = await client.get_shipment(op["awb"], fresh=True,
                                                         priority=Priority.WRITE)
                except TMSError as exc:
                    self._release(op["id"])
                    return OperationResult(Outcome.BLOCKED, exc.code, op["id"], state)
                if is_applied(action, payload, shipment):
                    return self._finish(op, State.RECONCILED, "ALREADY_PRESENT", shipment,
                                        via="already_present")
                code = (self._date_error(action, payload)
                        or refusal(action, shipment, self._settings.allow_rebooking))
                if code:
                    return self._finish(op, State.FAILED, code, shipment)
        elif state is State.IN_PROGRESS:
            self._mark_unknown(op, "INTERRUPTED")
        return await self._drive(client, self._get(op["id"]), may_send=may_send)

    async def _drive(self, client: TMSClient, op: sqlite3.Row, *, may_send: bool,
                     actor: str = "system") -> OperationResult:
        action, payload = Action(op["action"]), self._cipher.open(op["payload_enc"])
        opt_out = action is Action.OPT_OUT
        unclear = op["state"] == State.UNKNOWN
        sends = 0
        try:
            while True:
                if unclear:
                    verdict = await self._reconcile(client, op, action, payload)
                    if verdict == "APPLIED":
                        return self._finish(op, State.RECONCILED, None, via="read")
                    if opt_out:  # repeating an opt-out is harmless; losing one is not
                        if sends >= self._settings.write_max_sends:
                            return self._result(self._get(op["id"]))
                    elif verdict != "CLEAR":
                        return self._finish(op, State.ESCALATED, verdict)
                    elif not may_send:
                        return self._finish(op, State.ESCALATED, "NOT_FOUND_AFTER_READS")
                    elif op["sends"] + sends >= self._settings.write_max_sends:
                        return self._finish(op, State.ESCALATED, "RESEND_LIMIT")
                    elif code := self._date_error(action, payload):
                        return self._finish(op, State.ESCALATED, code)
                sends += 1
                try:
                    response = await client.write(
                        op["awb"], action.value, _wire_payload(op, action, payload),
                        op["idempotency_key"], before_send=self._sender(op, action, payload, actor))
                except TMSRejected as exc:
                    # After an unclear send, a rejection does not prove the first one failed.
                    return self._finish(op, State.ESCALATED if unclear else State.FAILED, exc.code)
                except TMSUnavailable as exc:
                    if opt_out:
                        self._set_state(op, State.PENDING, exc.code)
                        return self._result(self._get(op["id"]))
                    return self._finish(op, State.ESCALATED if unclear else State.FAILED, exc.code)
                except TMSAmbiguousWrite as exc:
                    self._mark_unknown(op, exc.code)
                    unclear = True
                    continue
                body = response.body
                if body.get("awb") == op["awb"] and is_applied(action, payload, body):
                    state = State.RECONCILED if response.replayed else State.SUCCEEDED
                    return self._finish(op, state, None, body,
                                        via="replay" if response.replayed else "response")
                # A 200 is not proof: the TMS can replay a different, older result.
                self._mark_unknown(op, "RESPONSE_MISMATCH")
                unclear = True
        except _LeaseLost:
            return OperationResult(Outcome.BLOCKED, "IN_PROGRESS_ELSEWHERE", op["id"])
        finally:
            self._release(op["id"])

    async def _reconcile(self, client, op, action, payload) -> str:
        """APPLIED, CLEAR (safe to resend), or a reason why a person must look."""
        clear = 0
        for delay in self._settings.reconcile_delays_s:
            await self._sleep(delay)
            verdict = await self._read_verdict(client, op, action, payload)
            if verdict == "CLEAR":
                clear += 1
            elif verdict != "UNREADABLE":
                return verdict
        return "CLEAR" if clear >= self._settings.reconcile_min_clear_reads else "UNREADABLE"

    async def _read_verdict(self, client, op, action, payload) -> str:
        try:
            shipment = await client.get_shipment(op["awb"], fresh=True, priority=Priority.WRITE)
        except TMSError:
            return "UNREADABLE"
        reference = _reference(op)
        copies = sum(reference in str(entry.get("detail") or "")
                     for entry in shipment.get("timeline") or [])
        if copies > 1:
            return "DUPLICATE_DETECTED"
        if is_applied(action, payload, shipment):
            return "APPLIED"
        if copies:
            return "SUPERSEDED_IN_TMS"
        return refusal(action, shipment, self._settings.allow_rebooking) or "CLEAR"

    async def _resolve(self, operation_id, applied, actor) -> OperationResult:
        op = self._get(operation_id)
        if op is None:
            return OperationResult(Outcome.REFUSED, "NOT_FOUND")
        action = Action(op["action"])
        client = self._gateway.client(op["tenant_id"])
        async with self._lock(op["tenant_id"], op["awb"], action):
            op = self._get(operation_id)
            if op["state"] != State.ESCALATED:
                return self._result(op)
            payload = self._cipher.open(op["payload_enc"])
            try:
                shipment = await client.get_shipment(op["awb"], fresh=True)
            except TMSError as exc:
                return OperationResult(Outcome.UNCLEAR, exc.code, op["id"], State.ESCALATED)
            present = is_applied(action, payload, shipment)
            if applied != present:
                return OperationResult(Outcome.UNCLEAR, "TMS_DISAGREES", op["id"],
                                       State.ESCALATED, shipment)
            with self._db.transaction() as tx:
                add_event(tx, op["tenant_id"], op["awb"], "TMS_WRITE_RESOLVED", actor=actor,
                          operation_id=op["id"], conversation_id=op["conversation_id"],
                          action=action.value, outcome="applied" if present else "not_applied")
            return self._finish(op, State.RECONCILED if present else State.FAILED,
                                "OPERATOR_RESOLVED", shipment, via="operator")

    # Journal updates

    def _claim(self, operation_id: str) -> bool:
        with self._db.transaction() as tx:
            return tx.execute(
                f"UPDATE tms_operations SET lease_owner=?, lease_until=? WHERE id=?"
                f" AND (lease_owner=? OR lease_until<?) AND {_UNRESOLVED_SQL}",
                (self._owner, self._now() + self._settings.operation_lease_s, operation_id,
                 self._owner, self._now())).rowcount == 1

    def _release(self, operation_id: str) -> None:
        with self._db.transaction() as tx:
            tx.execute("UPDATE tms_operations SET lease_until=0 WHERE id=? AND lease_owner=?",
                       (operation_id, self._owner))

    def _sender(self, op, action, payload, actor) -> Callable[[], None]:
        """Commit IN_PROGRESS and renew the lease before the request leaves."""
        recorded = False

        def before_send() -> None:
            nonlocal recorded
            if not self._claim(op["id"]):
                raise _LeaseLost
            if recorded:
                return
            recorded = True
            with self._db.transaction() as tx:
                tx.execute("UPDATE tms_operations SET state=?, sends=sends+1, updated_at=?"
                           " WHERE id=?", (State.IN_PROGRESS, utcnow(), op["id"]))
                sends = tx.execute("SELECT sends FROM tms_operations WHERE id=?",
                                   (op["id"],)).fetchone()[0]
                add_event(tx, op["tenant_id"], op["awb"], "TMS_WRITE_ATTEMPT", actor=actor,
                          operation_id=op["id"], conversation_id=op["conversation_id"],
                          send=sends, reference=_reference(op), **_event_fields(action, payload))
        return before_send

    def _set_state(self, op, state: State, code: str | None) -> None:
        with self._db.transaction() as tx:
            tx.execute("UPDATE tms_operations SET state=?, code=?, updated_at=? WHERE id=?",
                       (state, code, utcnow(), op["id"]))

    def _mark_unknown(self, op, code: str) -> None:
        with self._db.transaction() as tx:
            tx.execute("UPDATE tms_operations SET state=?, code=?, updated_at=? WHERE id=?",
                       (State.UNKNOWN, code, utcnow(), op["id"]))
            add_event(tx, op["tenant_id"], op["awb"], "TMS_WRITE_UNKNOWN", operation_id=op["id"],
                      conversation_id=op["conversation_id"], action=op["action"], code=code)

    def _finish(self, op, state: State, code: str | None, shipment: dict | None = None,
                via: str | None = None) -> OperationResult:
        events = {
            State.SUCCEEDED: ("TMS_WRITE_CONFIRMED",),
            State.RECONCILED: ("TMS_WRITE_RECONCILED", "TMS_WRITE_CONFIRMED"),
            State.FAILED: ("TMS_WRITE_FAILED",),
            State.ESCALATED: ("TMS_WRITE_ESCALATED",),
        }[state]
        with self._db.transaction() as tx:
            tx.execute("UPDATE tms_operations SET state=?, code=?, lease_until=0, updated_at=?"
                       " WHERE id=?", (state, code, utcnow(), op["id"]))
            for event in events:
                add_event(tx, op["tenant_id"], op["awb"], event, operation_id=op["id"],
                          conversation_id=op["conversation_id"], action=op["action"],
                          code=code, via=via)
        return self._result(self._get(op["id"]), shipment)

    def _blocked_event(self, earlier, conversation_id, actor) -> None:
        with self._db.transaction() as tx:
            add_event(tx, earlier["tenant_id"], earlier["awb"], "TMS_WRITE_BLOCKED", actor=actor,
                      operation_id=earlier["id"], conversation_id=conversation_id,
                      action=earlier["action"], code="EARLIER_WRITE_UNRESOLVED")

    @staticmethod
    def _result(op: sqlite3.Row, shipment: dict | None = None) -> OperationResult:
        state = State(op["state"])
        outcome = {State.SUCCEEDED: Outcome.CONFIRMED, State.RECONCILED: Outcome.CONFIRMED,
                   State.FAILED: Outcome.REFUSED}.get(state, Outcome.UNCLEAR)
        return OperationResult(outcome, op["code"], op["id"], state, shipment)


def _lane(action: Action) -> str:
    return "opt_out" if action is Action.OPT_OUT else "shipment"


def _reference(op: sqlite3.Row) -> str:
    return f"RESQ-{op['id'][:12]}"


def _wire_payload(op: sqlite3.Row, action: Action, payload: dict) -> dict:
    """The TMS copies these fields into its timeline, which lets a read find this write."""
    if action is Action.REATTEMPT:
        return {**payload, "note": _reference(op)}
    if action is Action.RTO:
        return {"reason": f"Customer confirmed return {_reference(op)}"}
    return payload


def _event_fields(action: Action, payload: dict) -> dict:
    """Never includes the address."""
    fields = {"action": action.value}
    if action is Action.REATTEMPT:
        fields |= {"date": payload["date"], "slot": payload["slot"]}
    return fields
