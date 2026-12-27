"""Conversation orchestrator.

Stages for each customer message: store and mask, opt-out check, understanding,
state transition, rule and permission checks, confirmation, journalled TMS write, reply.
The state is saved after each message and before each write.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from weakref import WeakValueDictionary

from app import nlu, replies, safety
from app.config import BrandConfig, BrandDirectory, Settings
from app.crypto import Cipher
from app.db import Database, add_event, utcnow
from app.ingest import Ingestor
from app.llm import LanguageModel
from app.nlu import Intent, Understanding
from app.operations import (BOOKING_WINDOW_DAYS, IST, SUNDAY, Action, OperationResult,
                            OperationService, Outcome, booking_date_error)
from app.pincode import PILOT_PREFIXES, Answer, check_pincode
from app.tenants import TMSGateway
from app.voice_fallback import VoiceFallback
from app.text import clean

log = logging.getLogger("resq.agent")

CITY_LANGUAGE = {"Chennai": "ta", "Coimbatore": "ta", "Pune": "en", "Hyderabad": "en",
                 "Bengaluru": "en"}  # as observed in the 2,000 supplied NDRs; the rest are Hindi
SLOT_ENDS = {"morning": 12, "afternoon": 16, "evening": 21}
MAX_MESSAGE = 1000


class ConvState(StrEnum):
    INITIATED = "INITIATED"
    CONTACTED = "CONTACTED"
    AWAITING_RESPONSE = "AWAITING_RESPONSE"
    COLLECTING = "COLLECTING_INFORMATION"
    VALIDATING = "VALIDATING_INFORMATION"
    CONFIRMING = "AWAITING_CONFIRMATION"
    ACTION_PENDING = "ACTION_PENDING"
    RESOLVED = "RESOLVED"
    RESCHEDULED = "RESCHEDULED"
    ADDRESS_UPDATED = "ADDRESS_UPDATED"
    RTO_CONFIRMED = "RTO_CONFIRMED"
    HUMAN = "HUMAN_HANDOFF"
    OPTED_OUT = "OPTED_OUT"
    CLOSED = "CLOSED"


S = ConvState
_TALKING = {S.COLLECTING, S.VALIDATING, S.CONFIRMING, S.HUMAN, S.OPTED_OUT, S.CLOSED}
_WAITING = {S.AWAITING_RESPONSE, S.COLLECTING, S.CONFIRMING}  # the customer owes a reply
TRANSITIONS: dict[ConvState, set[ConvState]] = {
    S.INITIATED: {S.CONTACTED, S.OPTED_OUT, S.HUMAN},
    S.CONTACTED: {S.AWAITING_RESPONSE},
    S.AWAITING_RESPONSE: _TALKING,
    S.COLLECTING: _TALKING,
    S.VALIDATING: _TALKING,
    S.CONFIRMING: _TALKING | {S.ACTION_PENDING},
    S.ACTION_PENDING: {S.RESCHEDULED, S.ADDRESS_UPDATED, S.RESOLVED, S.RTO_CONFIRMED, S.COLLECTING,
                       S.HUMAN, S.OPTED_OUT},
    S.ADDRESS_UPDATED: _TALKING | {S.ACTION_PENDING},
    S.RESOLVED: _TALKING | {S.ACTION_PENDING},
    S.RESCHEDULED: _TALKING,
    S.RTO_CONFIRMED: {S.HUMAN, S.OPTED_OUT, S.CLOSED},
    S.HUMAN: {S.AWAITING_RESPONSE, S.RESCHEDULED, S.RTO_CONFIRMED, S.OPTED_OUT, S.CLOSED},
    S.CLOSED: {S.COLLECTING, S.VALIDATING, S.CONFIRMING, S.HUMAN, S.OPTED_OUT},
    S.OPTED_OUT: set(),
}


class InvalidTransition(Exception):
    pass


class Conflict(Exception):
    """An operator asked for something the conversation does not allow now."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class NotFound(Exception):
    """The conversation or the shipment does not exist."""


@dataclass
class Memory:
    """What the customer has told us. Stored encrypted."""
    line1: str | None = None
    landmark: str | None = None
    landmark_declined: bool = False
    city: str | None = None
    pincode: str | None = None
    pincode_city: str | None = None
    address_wanted: bool = False
    address_done: bool = False
    date: str | None = None
    slot: str | None = None
    booked: dict | None = None
    prepaid_wanted: bool = False
    prepaid_done: bool = False
    pending: list[dict] = field(default_factory=list)  # [{"action", "payload"}] awaiting a yes
    pending_kind: str | None = None  # "plan", "refused" or "not_ordered"
    asked: str | None = None
    misses: int = 0
    off_topic: int = 0


class Conversation:
    """One loaded conversation. Changes are saved together by Agent._save."""

    def __init__(self, row, shipment, memory: Memory, brand: BrandConfig, vault: dict):
        self.id, self.tenant_id, self.awb = row["id"], row["tenant_id"], row["awb"]
        self.state = S(row["state"])
        self.language, self.owner, self.version = row["language"], row["owner"], row["version"]
        self.reminder_sent, self.deadline_at = row["reminder_sent"], row["deadline_at"]
        self.honour_opt_out = bool(row["honour_opt_out"])
        self.shipment, self.memory, self.brand, self.vault = shipment, memory, brand, vault

    def move(self, state: ConvState) -> None:
        if state is self.state:
            return
        if state not in TRANSITIONS[self.state]:
            raise InvalidTransition(f"{self.state} to {state}")
        self.state = state


class Agent:
    def __init__(self, db: Database, cipher: Cipher, gateway: TMSGateway, operations: OperationService,
                 ingestor: Ingestor, settings: Settings, brands: BrandDirectory, llm: LanguageModel,
                 voice: VoiceFallback, *,
                 now: Callable[[], datetime] = lambda: datetime.now(IST)):
        self._db, self._cipher, self._gateway, self._ops = db, cipher, gateway, operations
        self._ingestor, self._settings, self._brands, self._llm = ingestor, settings, brands, llm
        self._voice = voice
        self._now = now
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._running: set[asyncio.Task] = set()

    # Public entry points

    async def start(self, tenant_id: str, awb: str, *, respect_customer_opt_out: bool = True) -> tuple[str, list[str]]:
        """Load the NDR and send the opening message. Repeating it does not send twice."""
        return await self._protect(self._start(tenant_id, awb, respect_customer_opt_out))

    async def receive(self, conversation_id: str, text: str, *, message_id: str | None = None,
                      spoken: bool = False) -> list[str]:
        """Handle one customer message and return the replies, after any TMS write has settled.
        `spoken` marks text that was written down from a voice note."""
        return await self._protect(self._receive(conversation_id, text, message_id, time.time(), spoken))

    async def receive_unreadable(self, conversation_id: str, kind: str, *, message_id: str | None = None) -> list[str]:
        """A customer message without usable text: `kind` is "voice" or "other"."""
        return await self._protect(self._receive_unreadable(conversation_id, kind, message_id, time.time()))

    async def replace_chat(self, conversation_id: str) -> None:
        """The person asked for a new test parcel, so this chat must not remind them later."""
        await self._protect(self._replace_chat(conversation_id))

    async def drain(self) -> None:
        await asyncio.gather(*self._running, return_exceptions=True)

    async def _protect(self, work):
        """A client that disconnects must not stop a conversation half way."""
        task = asyncio.create_task(work)
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        return await asyncio.shield(task)

    def _lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    # Starting

    async def _start(self, tenant_id, awb, respect_opt_out) -> tuple[str, list[str]]:
        async with self._lock(f"start:{tenant_id}:{awb}"):
            existing = self._db.one(
                "SELECT id, state FROM conversations WHERE tenant_id=? AND awb=? ORDER BY rowid DESC LIMIT 1",
                (tenant_id, awb))
            if existing and existing["state"] not in (S.CLOSED, S.RTO_CONFIRMED):
                sent = self._db.all("SELECT id FROM messages WHERE conversation_id=? AND sender='agent' AND reply_to IS NULL"
                                    " ORDER BY rowid LIMIT 1", (existing["id"],))
                return existing["id"], [self._original(tenant_id, awb, m["id"]) for m in sent]
            client = self._gateway.client(tenant_id)
            ndr = await client.get_ndr(awb)
            if ndr is None:
                raise NotFound("shipment")
            self._ingestor.store_many(tenant_id, [ndr])
            shipment = self._db.one("SELECT * FROM shipments WHERE tenant_id=? AND awb=?", (tenant_id, awb))
            if shipment is None:
                raise NotFound("shipment")
            tms = await client.get_shipment(awb, fresh=True)
            silent = tms.get("opted_out") is True or (
                respect_opt_out and self._customer_opted_out(tenant_id, awb))

            brand = self._brands.get(shipment["brand"])
            language = shipment["preferred_language"]
            if language not in nlu.LANGUAGES:
                language = CITY_LANGUAGE.get(shipment["city"], "hi")
            if language not in brand.languages:
                language = brand.languages[0]
            conversation_id = uuid.uuid4().hex
            now = utcnow()
            with self._db.transaction() as tx:
                tx.execute("INSERT INTO conversations (id, tenant_id, awb, state, language, slots_enc, honour_opt_out,"
                           " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                           (conversation_id, tenant_id, awb, S.INITIATED, language, self._cipher.seal(vars(Memory())), respect_opt_out, now, now))
            conv = self._load(conversation_id)
            if silent:
                conv.move(S.OPTED_OUT)
                self._save(conv)
                return conversation_id, []
            key = f"open_{shipment['reason_code']}"
            reply = self._say(conv, key if key in replies.TEXT else "open_OTHER")
            if shipment["reason_code"] == "ADDRESS_ISSUE":
                conv.memory.asked = "line1"
            conv.move(S.CONTACTED)
            conv.move(S.AWAITING_RESPONSE)
            self._save(conv, [reply], events=[("OUTREACH_SENT", {
                "language": language, "reason_code": shipment["reason_code"], "brand": brand.name})])
            return conversation_id, [reply[0]]

    # Receiving

    async def _receive(self, conversation_id, text, message_id, arrived, spoken=False) -> list[str]:
        async with self._lock(conversation_id):
            conv = self._load(conversation_id)
            text = clean(text)[:MAX_MESSAGE]
            repeat = self._repeated(conv, text, message_id, arrived)
            if repeat is not None:
                return repeat
            understood = nlu.understand(text, self._today(), asked=conv.memory.asked, brand=conv.brand.name)
            understood = replace(understood, spoken=spoken)
            if spoken and conv.language in ("hi", "hinglish") and understood.language in ("hi", "hinglish"):
                understood = replace(understood, language=conv.language)  # the script is the model's choice, not the customer's
            inbound = self._store_inbound(conv, text, understood, message_id, arrived)
            if conv.state is S.OPTED_OUT:
                return []
            if understood.has(Intent.STOP):  # before the LLM, and also while a person owns the chat
                if understood.language in conv.brand.languages:
                    conv.language = understood.language
                return await self._opt_out(conv, inbound)
            if conv.owner:
                return []
            if understood.language in conv.brand.languages:
                conv.language = understood.language
            if conv.state is S.ACTION_PENDING:  # the process stopped during a write
                out = await self._perform(conv)
            elif conv.state is S.HUMAN:
                out = [self._say(conv, "handoff")]
            else:
                understood = await self._ask_llm(conv, text, understood)
                out = await self._respond(conv, understood)
            merged = _join(out)
            self._save(conv, [merged], reply_to=inbound)
            return [merged[0]]

    async def _receive_unreadable(self, conversation_id, kind, message_id, arrived) -> list[str]:
        async with self._lock(conversation_id):
            conv = self._load(conversation_id)
            key = f"{conv.id}:{message_id}" if message_id else None
            if key and (row := self._db.one("SELECT id FROM messages WHERE dedupe_key=?", (key,))):
                return self._answers(conv, row["id"])
            note = "(voice note, not understood)" if kind == "voice" else "(a message that is not text)"
            with self._db.transaction() as tx:
                inbound = self._add_message(tx, conv, "customer", note, note, dedupe_key=key, at=arrived)
                if kind == "voice":
                    add_event(tx, conv.tenant_id, conv.awb, "VOICE_NOTE_UNCLEAR", actor="customer", conversation_id=conv.id)
            if conv.state is S.OPTED_OUT or conv.owner:
                return []
            out = self._miss(conv) if conv.state in _WAITING else None
            reply = _join(out or [self._say(conv, "voice_unclear" if kind == "voice" else "only_text")])
            self._save(conv, [reply], reply_to=inbound)
            return [reply[0]]

    async def _replace_chat(self, conversation_id) -> None:
        async with self._lock(conversation_id):
            conv = self._load(conversation_id)
            if conv.state in _WAITING and not conv.owner:
                conv.memory.pending, conv.memory.pending_kind = [], None
                conv.move(S.CLOSED)
                self._save(conv, events=[("CHAT_REPLACED", {})], actor="customer")

    async def _opt_out(self, conv, inbound=None) -> list[str]:
        conv.move(S.OPTED_OUT)
        conv.memory.pending = []
        conv.owner = None
        reply = self._say(conv, "opted_out")
        with self._db.transaction() as tx:
            tx.execute("INSERT OR IGNORE INTO opt_outs VALUES (?,?,?)",
                       (conv.tenant_id, self._phone_tag(conv.tenant_id, conv.awb), utcnow()))
        # Saved first: automation is off even if the TMS cannot be reached.
        self._save(conv, [reply], reply_to=inbound, events=[("OPTED_OUT", {})])
        await self._ops.execute(conv.tenant_id, conv.awb, Action.OPT_OUT, conversation_id=conv.id)
        return [reply[0]]

    # Silence: one reminder, an optional call, then a person

    async def follow_up(self, *, only: str | None = None) -> int:
        """Act on conversations whose waiting time is over. `only` ends one wait early."""
        due = [only] if only else [r["id"] for r in self._db.all(
            "SELECT id FROM conversations WHERE deadline_at<=? ORDER BY deadline_at LIMIT 200", (self._stamp(),))]
        acted = 0
        for conversation_id in due:
            try:
                acted += await self._protect(self._follow_up(conversation_id, skip_wait=only is not None))
            except NotFound:
                raise
            except Exception as exc:  # one conversation must not stop the others
                log.error("follow-up failed conversation=%s error=%s", conversation_id, type(exc).__name__)
        return acted

    async def _follow_up(self, conversation_id, skip_wait) -> bool:
        async with self._lock(conversation_id):
            conv = self._load(conversation_id)  # the customer may have replied since the search
            if conv.deadline_at is None or (conv.deadline_at > self._stamp() and not skip_wait):
                return False
            if conv.honour_opt_out and self._customer_opted_out(conv.tenant_id, conv.awb):
                conv.move(S.OPTED_OUT)  # they said STOP about another parcel
                self._save(conv, events=[("OPTED_OUT", {"via": "another_shipment"})])
                return True
            first, last = self._settings.contact_hours
            may_contact = skip_wait or first <= self._now().hour < last
            if not conv.reminder_sent:
                if not may_contact:
                    return False
                conv.reminder_sent = 1
                self._save(conv, [self._say(conv, "reminder")], events=[("REMINDER_SENT", {"language": conv.language})])
                return True
            called = self._db.one("SELECT 1 FROM voice_calls WHERE conversation_id=?", (conv.id,))
            if self._voice.enabled and conv.brand.voice_fallback and not called:
                if not may_contact:
                    return False
                if await self._call(conv):
                    return True
            conv.memory.pending, conv.memory.pending_kind = [], None
            conv.move(S.HUMAN)
            self._save(conv, events=[("NEEDS_HUMAN", {"code": "NO_REPLY"})])
            return True

    async def _call(self, conv) -> bool:
        call_id = uuid.uuid4().hex
        with self._db.transaction() as tx:
            tx.execute("INSERT INTO voice_calls (id, conversation_id, provider, simulated, status, created_at)"
                       " VALUES (?,?,?,?,'REQUESTED',?)",
                       (call_id, conv.id, self._voice.provider, self._voice.simulated, utcnow()))
        phone = self._secret(conv.tenant_id, conv.awb, "[PHONE]")
        result = await self._voice.call(call_id, phone, self.call_script(conv), conv.language)
        with self._db.transaction() as tx:
            tx.execute("UPDATE voice_calls SET status=?, provider_ref=? WHERE id=?", (result.status, result.reference, call_id))
            if result.status != "FAILED":
                add_event(tx, conv.tenant_id, conv.awb, "VOICE_FALLBACK_TRIGGERED", actor="agent", conversation_id=conv.id,
                          simulated=self._voice.simulated, provider=self._voice.provider, state=result.status)
        if result.status == "FAILED":
            return False
        self._save(conv)  # starts the last wait
        return True

    def call_script(self, conv) -> str:
        script = self._say(conv, "call")[0]
        return f"{script} {self._say(conv, 'call_keys')[0]}" if self._voice.takes_keys else script

    async def call_answered(self, call_id: str, digit: str) -> None:
        return await self._protect(self._call_answered(call_id, digit))

    async def _call_answered(self, call_id, digit) -> None:
        call = self._db.one("SELECT * FROM voice_calls WHERE id=?", (call_id,))
        if call is None:
            raise NotFound("call")
        async with self._lock(call["conversation_id"]):
            conv = self._load(call["conversation_id"])
            with self._db.transaction() as tx:
                first = tx.execute("UPDATE voice_calls SET digit=? WHERE id=? AND digit IS NULL", (digit, call_id)).rowcount
                if first:
                    add_event(tx, conv.tenant_id, conv.awb, "VOICE_ANSWERED", actor="customer", conversation_id=conv.id,
                              digit=digit, simulated=bool(call["simulated"]))
            if not first or conv.state is S.OPTED_OUT:
                return
            if digit == "9":
                await self._opt_out(conv)
            elif digit == "1" and not conv.owner and conv.state in _WAITING:
                self._handoff(conv, "ASKED_ON_CALL")
                self._save(conv)

    # People: only the owner may write, and the agent is silent while there is one

    async def take_over(self, conversation_id: str, operator: str, *, replace_owner: bool = False) -> None:
        """Pause automation. Waits for a reply or TMS write that is already under way."""
        await self._protect(self._take_over(conversation_id, operator, replace_owner))

    async def _take_over(self, conversation_id, operator, replace_owner) -> None:
        async with self._lock(conversation_id):
            conv = self._load(conversation_id)
            if conv.state is S.OPTED_OUT:
                raise Conflict("OPTED_OUT")
            if conv.owner == operator:
                return
            if conv.owner and not replace_owner:
                raise Conflict("OWNED_BY_ANOTHER_PERSON")
            conv.owner = operator
            conv.memory.pending, conv.memory.pending_kind = [], None
            conv.move(S.HUMAN)
            self._save(conv, events=[("HUMAN_TAKEOVER", {})], actor=operator)

    async def reply_as(self, conversation_id: str, operator: str, text: str, *, message_id: str) -> None:
        await self._protect(self._reply_as(conversation_id, operator, text, message_id))

    async def _reply_as(self, conversation_id, operator, text, message_id) -> None:
        async with self._lock(conversation_id):
            conv = self._owned(conversation_id, operator)
            key = f"{conv.id}:operator:{message_id}"
            if self._db.one("SELECT 1 FROM messages WHERE dedupe_key=?", (key,)):
                return  # a double click
            text = clean(text)[:MAX_MESSAGE]
            masked, _ = safety.mask(text, name=conv.vault["name"], spans=nlu.understand(text, self._today()).spans)
            with self._db.transaction() as tx:
                self._add_message(tx, conv, "human", text, masked, dedupe_key=key)

    async def act_as(self, conversation_id: str, operator: str, action: Action, payload: dict) -> OperationResult:
        """A person records what the customer decided. The same journal and brand rules apply."""
        return await self._protect(self._act_as(conversation_id, operator, action, payload))

    async def _act_as(self, conversation_id, operator, action, payload) -> OperationResult:
        async with self._lock(conversation_id):
            conv = self._owned(conversation_id, operator)
            if not conv.brand.allows(action):
                raise Conflict("BRAND_NOT_ALLOWED")
            result = await self._ops.execute(conv.tenant_id, conv.awb, action, payload,
                                             conversation_id=conv.id, actor=operator)
            if result.confirmed:
                if action is Action.ADDRESS:
                    self._vault(conv, "[ADDRESS]", {"landmark": None, **payload})
                    conv.memory.address_done, conv.memory.address_wanted = True, False
                elif action is Action.PREPAID:
                    conv.memory.prepaid_done = True
                self._save(conv)
            return result

    async def resume(self, conversation_id: str, operator: str) -> None:
        """Give the conversation back to the agent."""
        await self._protect(self._release(conversation_id, operator, S.AWAITING_RESPONSE, "AUTOMATION_RESUMED"))

    async def close(self, conversation_id: str, operator: str) -> None:
        await self._protect(self._release(conversation_id, operator, S.CLOSED, "OPERATOR_CLOSED"))

    async def _release(self, conversation_id, operator, state, event) -> None:
        async with self._lock(conversation_id):
            conv = self._owned(conversation_id, operator)
            if self._db.one("SELECT 1 FROM tms_operations WHERE tenant_id=? AND awb=? AND lane='shipment'"
                            " AND state IN ('PENDING','IN_PROGRESS','UNKNOWN','ESCALATED')", (conv.tenant_id, conv.awb)):
                raise Conflict("WRITE_UNRESOLVED")
            confirmed = {r["action"]: self._cipher.open(r["payload_enc"]) for r in self._db.all(
                "SELECT action, payload_enc FROM tms_operations WHERE tenant_id=? AND awb=?"
                " AND state IN ('SUCCEEDED','RECONCILED') ORDER BY rowid", (conv.tenant_id, conv.awb))}
            m = conv.memory
            m.misses, m.off_topic, m.asked = 0, 0, None
            m.booked = confirmed.get(Action.REATTEMPT, m.booked)
            if Action.RTO in confirmed:
                state = S.RTO_CONFIRMED
            elif m.booked:
                state = S.RESCHEDULED
            conv.owner = None
            conv.move(state)
            self._save(conv, events=[(event, {})], actor=operator)

    def _owned(self, conversation_id, operator) -> Conversation:
        conv = self._load(conversation_id)
        if conv.owner != operator:  # also true after a STOP, which removes the owner
            raise Conflict("NOT_THE_OWNER")
        return conv

    async def _ask_llm(self, conv, text, understood) -> Understanding:
        masked, _ = safety.mask(text, name=conv.vault["name"], spans=understood.spans)
        if (not self._llm.enabled or not nlu.worth_asking_llm(understood, text, asked=conv.memory.asked)
                or not safety.safe_for_llm(masked, understood)):
            return understood
        proposal = await self._llm.classify(masked, state=conv.state, today=self._today(), conversation_id=conv.id)
        if proposal is None:
            return understood
        return nlu.merge_llm(understood, intent=proposal.as_intent, language=proposal.language,
                             day=proposal.delivery_date, slot=proposal.slot, pending=(conv.memory.pending_kind or "plan") if conv.memory.pending else None)

    # Deciding

    async def _respond(self, conv: Conversation, u: Understanding) -> list:
        m = conv.memory
        actionable = u.has_time or u.has_address or u.has(Intent.PREPAID, Intent.REFUSE, Intent.NOT_ORDERED)
        if u.has(Intent.ABUSE):
            if not actionable:
                if conv.state is S.CLOSED:
                    return [self._say(conv, "ended")]
                conv.move(S.CLOSED)
                self._event(conv, "CLOSED_ABUSE")
                return [self._say(conv, "abuse_close")]
            return [self._say(conv, "calm"), *await self._respond(conv, _without(u, Intent.ABUSE))]
        if u.has(Intent.FRAUD):
            return self._handoff(conv, "FRAUD_CONCERN")
        if u.has(Intent.RECEIVED, Intent.PAID):
            return self._handoff(conv, "CUSTOMER_REPORTS_DONE")
        if u.has(Intent.HUMAN) and not (u.has_address or u.has(Intent.PREPAID) or (u.dates and u.slot)):
            return self._handoff(conv, "CUSTOMER_ASKED")
        if u.has(Intent.WHO_ORDERED) or u.has(Intent.UNSURE_ORDER) and (
                u.has(Intent.NOT_ORDERED) or m.pending_kind == "not_ordered"):
            return self._handoff(conv, "UNSURE_WHO_ORDERED")
        if conv.state is S.RTO_CONFIRMED:
            if u.has(Intent.CONFIRM, Intent.GREETING) and not u.has(Intent.WANTS_ORDER) and not actionable:
                return [self._say(conv, "done_rto")]
            return self._handoff(conv, "CHANGE_AFTER_RETURN")
        if u.has(Intent.INJECTION):
            return await self._off_topic(conv)
        if u.has(Intent.DISCOUNT):
            if "discount" in conv.brand.escalate_on:
                return self._handoff(conv, "DISCOUNT_REQUEST")
            first = self._say(conv, "no_promise")
            if u.has_time or u.has_address or u.has(Intent.PREPAID, Intent.REFUSE):
                return [first, *await self._respond(conv, _without(u, Intent.DISCOUNT))]
            if m.pending:
                return [first, self._summary(conv)]
            m.asked = "choice"
            conv.move(S.COLLECTING)
            return [first]

        # Not wanted
        returning = m.pending_kind in nlu.RETURNS and bool(m.pending)
        if u.has(Intent.NOT_ORDERED) and m.pending_kind != "not_ordered":
            return self._propose_return(conv, "not_ordered")
        if u.has(Intent.REFUSE) and not returning:
            return self._propose_return(conv, "refused")

        changed = self._remember(conv, u)
        if returning:
            if u.has(Intent.WANTS_ORDER) or changed:
                m.pending, m.pending_kind = [], None
            elif u.has(Intent.CONFIRM, Intent.REFUSE, Intent.NOT_ORDERED):
                return await self._confirmed(conv, u)
            elif u.has(Intent.DENY):
                m.pending, m.pending_kind, m.asked = [], None, None
                conv.move(S.COLLECTING)
                return [self._say(conv, "kept_order"), *await self._continue(conv, u)]
            else:
                return await self._unsettled(conv, u)
        elif m.pending and not changed:
            if u.has(Intent.CONFIRM) and not u.has(Intent.DENY):
                return await self._confirmed(conv, u)
            if u.has(Intent.DENY) and not u.has(Intent.CONFIRM):
                m.pending, m.pending_kind = [], None
                m.date = m.slot = None
                if m.prepaid_wanted and not m.prepaid_done:
                    m.prepaid_wanted = False
                conv.move(S.COLLECTING)
                return self._miss(conv) or [self._say(conv, "ask_change")]
            return await self._unsettled(conv, u)
        return await self._continue(conv, u, changed=changed)

    def _remember(self, conv: Conversation, u: Understanding) -> bool:
        """Merge new details. True if anything differs from what we already had."""
        m = conv.memory
        before = dict(vars(m))
        if u.line1:
            if m.asked == "house" and m.line1 and not re.search(r"[^\W\d_]{4,}", u.line1.replace("flat", "").replace("house", "")):
                m.line1 = f"{u.line1}, {m.line1}"
            elif m.line1 and m.asked == "house" and m.line1.lower() not in u.line1.lower() and "," not in u.line1:
                m.line1 = f"{u.line1}, {m.line1}"
            else:
                m.line1 = u.line1
        if u.landmark:
            m.landmark, m.landmark_declined = u.landmark, False
        if u.city:
            m.city = u.city
        if u.pincode and u.pincode != m.pincode:
            m.pincode, m.pincode_city = u.pincode, None
            if not u.city:
                m.city = None
        if u.has(Intent.SAME_ADDRESS) and conv.vault["address"].get("line1"):
            on_file = conv.vault["address"]
            m.line1, m.city, m.pincode = on_file["line1"], on_file["city"], m.pincode or on_file["pincode"]
        if u.has_address:
            m.address_wanted, m.address_done = True, False
        if len(u.dates) == 1:
            m.date = u.dates[0].isoformat()
        if u.slot:
            m.slot = u.slot
        if u.has(Intent.PREPAID) and not m.prepaid_done:
            m.prepaid_wanted = True
        after = dict(vars(m))
        if m.booked and after["date"] == m.booked["date"] and after["slot"] == m.booked["slot"]:
            after["date"], after["slot"] = before["date"], before["slot"]
        return before != after or len(u.dates) > 1 or u.date_unclear or u.slot_unclear or bool(u.bad_pincode)

    async def _continue(self, conv: Conversation, u: Understanding, changed: bool = False) -> list:
        """Ask for the next missing detail, or read everything back for confirmation."""
        m, reason = conv.memory, conv.shipment["reason_code"]
        m.pending, m.pending_kind = [], None
        asked, m.asked = m.asked, None

        if not changed:
            if u.has(Intent.OFF_TOPIC):
                m.asked = asked
                return await self._off_topic(conv)
            if asked == "landmark" and u.has(Intent.DENY, Intent.NO_LANDMARK):
                m.landmark_declined = changed = True
            elif m.booked and not u.has(Intent.ADDRESS):
                return [self._booked(conv)]
            elif u.has(Intent.CONFIRM, Intent.WANTS_ORDER) and not u.has(Intent.DENY):
                if reason == "COD_NOT_READY" and not (m.prepaid_done or m.booked) and asked is None:
                    m.prepaid_wanted = changed = True
                elif reason == "ADDRESS_ISSUE" and asked == "line1" and u.has(Intent.CONFIRM) and not u.has(Intent.ADDRESS):
                    return self._miss(conv) or self._ask(conv, "line1")
            elif u.has(Intent.DENY) and not u.has(Intent.ADDRESS, Intent.NO_CASH, Intent.WANTS_ORDER):
                if (reason == "CUSTOMER_REFUSED" and asked is None) or asked == "choice":
                    return self._propose_return(conv, "refused")
                if reason == "COD_NOT_READY" and asked is None:
                    return self._ask(conv, "day_slot")
                return self._miss(conv) or self._ask(conv, "choice")
            elif u.has(Intent.NO_CASH) and not m.prepaid_wanted:
                return self._ask(conv, "payment")
            elif u.has(Intent.UNCLEAR):
                missed = self._miss(conv)
                if missed:
                    return missed
                m.asked = asked
                return [self._say(conv, "not_understood"), *self._ask(conv, asked or self._opening_need(conv))]
        if changed:
            # A new pincode may fail its check, so on its own it is not progress yet.
            if not (u.bad_pincode or u.pincode or u.date_unclear or len(u.dates) > 1):
                m.misses = 0

        conv.move(S.VALIDATING)
        prefix = [self._say(conv, "status")] if u.has(Intent.STATUS) and not changed else []

        # Address first: a courier cannot use a slot at the wrong address.
        if u.has(Intent.ADDRESS) or (reason == "ADDRESS_ISSUE" and not m.address_done):
            m.address_wanted, m.address_done = True, False
        need_address = m.address_wanted and not m.address_done
        if need_address:
            if problem := await self._address_gap(conv, u):
                return prefix + problem

        # A date that cannot be used is dealt with even if other details are missing.
        if len(u.dates) > 1:
            m.date = None
            m.asked = "day"
            return self._miss(conv) or [self._say(conv, "date_ambiguous", options=self._dates(conv, sorted(u.dates)))]
        if u.date_unclear and not m.date:
            return self._miss(conv) or self._bad_day(conv, "date_window")
        if u.slot_unclear and not m.slot:
            conv.move(S.COLLECTING)
            return self._miss(conv) or self._ask(conv, "slot" if m.date else "day_slot")
        if m.booked and (m.date, m.slot) != (m.booked["date"], m.booked["slot"]) and not self._settings.allow_rebooking:
            reply = self._say(conv, "change_booked", **self._when(conv, m.booked))
            self._handoff(conv, "CHANGE_AFTER_BOOKING")
            return [reply]
        if m.date and not m.booked:
            day = date.fromisoformat(m.date)
            if booking_date_error(day, self._today()):
                m.date = None
                return self._miss(conv) or self._bad_day(conv, "date_sunday" if day.weekday() == SUNDAY else "date_window")
            if m.date == self._today().isoformat() and m.slot and self._now().hour >= SLOT_ENDS[m.slot]:
                m.slot = None
                return self._miss(conv) or self._bad_day(conv, "slot_passed")

        plan = []
        if need_address:
            plan.append({"action": Action.ADDRESS, "payload": {
                "line1": m.line1, "landmark": m.landmark, "city": m.city, "pincode": m.pincode}})
        if m.prepaid_wanted and not m.prepaid_done:
            plan.append({"action": Action.PREPAID, "payload": {"mode": "prepaid"}})
        if m.date and m.slot and not m.booked:
            plan.append({"action": Action.REATTEMPT, "payload": {"date": m.date, "slot": m.slot}})
        elif (m.date or m.slot) and not m.booked:
            return prefix + self._ask(conv, "slot" if m.date else "day")
        if plan:
            if denied := [p for p in plan if not conv.brand.allows(p["action"])]:
                return self._handoff(conv, f"BRAND_{denied[0]['action'].replace('-', '_').upper()}_NOT_ALLOWED")
            m.pending, m.pending_kind, m.misses = plan, "plan", 0
            conv.move(S.CONFIRMING)
            return prefix + [self._summary(conv)]
        if m.booked:
            return prefix + [self._booked(conv)]
        return prefix + self._ask(conv, self._opening_need(conv))

    async def _address_gap(self, conv, u) -> list | None:
        """The next problem with the address, or None when it is complete and served."""
        m = conv.memory
        on_file = conv.vault["address"]
        only_pincode = m.pincode and not (m.line1 or m.landmark)
        if u.bad_pincode and not u.pincode:
            m.pincode = None
            m.asked = "pincode"
            conv.move(S.COLLECTING)
            return self._miss(conv) or [self._say(conv, "bad_pincode", pincode=u.bad_pincode)]
        if m.pincode and m.pincode_city is None:
            check = await check_pincode(self._gateway.client(conv.tenant_id), m.pincode)
            self._event(conv, "PINCODE_CHECKED", pincode_status="VALID_FORMAT" if check.valid_format else "INVALID",
                        recognised_city=check.city or "UNKNOWN", serviceable=check.serviceable,
                        cod_eligibility=check.cod_eligible)
            if check.serviceable is Answer.UNKNOWN:
                return self._handoff(conv, "SERVICEABILITY_UNKNOWN")
            if not check.usable:
                pincode, m.pincode = m.pincode, None
                m.asked = "pincode"
                conv.move(S.COLLECTING)
                return self._miss(conv) or [self._say(conv, "not_serviceable", pincode=pincode)]
            m.pincode_city = check.city or ""
        if only_pincode and conv.shipment["courier_remark"] == "Pincode mismatch":
            m.line1 = on_file["line1"]  # only the pincode was wrong, and the address is read back
            m.landmark_declined = True
        if not m.line1:
            return self._ask(conv, "line1")
        if not re.search(r"\d", m.line1):
            return self._ask(conv, "house")
        if not m.landmark and not m.landmark_declined:
            return self._ask(conv, "landmark")
        if not m.pincode:
            return self._ask(conv, "pincode")
        if not m.city:
            if m.pincode_city:
                m.city = m.pincode_city
            elif PILOT_PREFIXES.get(m.pincode[:3]) is None and on_file.get("pincode", "")[:3] == m.pincode[:3]:
                m.city = on_file.get("city")
            else:
                m.asked = "city"
                conv.move(S.COLLECTING)
                return [self._say(conv, "ask_city", pincode=m.pincode)]
        return None

    def _opening_need(self, conv) -> str:
        m, reason = conv.memory, conv.shipment["reason_code"]
        if reason == "ADDRESS_ISSUE" and not m.address_done:
            return "line1" if not m.line1 else "landmark" if not m.landmark else "pincode"
        return "payment" if reason == "COD_NOT_READY" and not m.prepaid_done else "day_slot"

    async def _off_topic(self, conv) -> list:
        m = conv.memory
        m.off_topic += 1
        if m.off_topic >= self._settings.max_misses:
            return self._handoff(conv, "REPEATED_OFF_TOPIC")
        first = self._say(conv, "redirect")
        if m.pending:
            return [first, self._summary(conv)]
        return [first, *self._ask(conv, m.asked or self._opening_need(conv))]

    async def _unsettled(self, conv, u) -> list:
        """Neither a clear yes nor a clear no to a question that needs one."""
        if u.has(Intent.OFF_TOPIC):
            return await self._off_topic(conv)
        return self._miss(conv) or [self._summary(conv)]

    def _propose_return(self, conv, kind: str) -> list:
        m = conv.memory
        if not conv.brand.allows("rto"):
            return self._handoff(conv, "BRAND_RTO_NOT_ALLOWED")
        m.date = m.slot = None
        m.pending, m.pending_kind, m.asked = [{"action": Action.RTO, "payload": {}}], kind, None
        conv.move(S.CONFIRMING)
        return [self._summary(conv)]

    # Acting

    async def _confirmed(self, conv: Conversation, u: Understanding) -> list:
        """A spoken yes was written down by a model, and no model may release a write."""
        return [self._say(conv, "type_yes")] if u.spoken else await self._perform(conv)

    async def _perform(self, conv: Conversation) -> list:
        """Run the confirmed plan. Success is only reported for writes the TMS holds."""
        m = conv.memory
        out = []
        while m.pending:
            step = m.pending[0]
            action, payload = Action(step["action"]), step["payload"]
            if not conv.brand.allows(action):
                return out + self._handoff(conv, "BRAND_NOT_ALLOWED")
            if conv.state is not S.ACTION_PENDING:
                conv.move(S.ACTION_PENDING)
                self._event(conv, "OUTCOME_CAPTURED", outcome=action.value, reason_code=m.pending_kind,
                            date=payload.get("date"), slot=payload.get("slot"))
            self._save(conv)
            result = await self._ops.execute(conv.tenant_id, conv.awb, action, payload, conversation_id=conv.id)
            if not result.confirmed:
                return out + self._not_done(conv, action, payload, result)
            m.pending = m.pending[1:]
            m.misses = 0
            if action is Action.ADDRESS:
                m.address_done, m.address_wanted = True, False
                self._vault(conv, "[ADDRESS]", payload)
                conv.vault["address"] = payload
                conv.move(S.ADDRESS_UPDATED)
                out.append(self._say(conv, "done_address"))
            elif action is Action.PREPAID:
                m.prepaid_done = True
                conv.move(S.RESOLVED)
                link = (result.shipment or {}).get("payment_link")
                if not link:
                    shipment = await self._gateway.client(conv.tenant_id).get_shipment(conv.awb)
                    link = shipment.get("payment_link") or ""
                out.append(self._say(conv, "done_prepaid", link=link))
            elif action is Action.REATTEMPT:
                m.booked = payload
                conv.move(S.RESCHEDULED)
                out.append(self._say(conv, "done_reattempt", **self._when(conv, payload)))
            else:
                conv.move(S.RTO_CONFIRMED)
                self._event(conv, "CLOSED_POLITE_REFUSAL")
                out.append(self._say(conv, "done_rto"))
        m.pending_kind = m.asked = None
        if conv.state in (S.ADDRESS_UPDATED, S.RESOLVED):
            # The TMS leaves the shipment undelivered until a new attempt is booked.
            if m.booked:
                conv.move(S.COLLECTING)
                out.append(self._booked(conv))
            else:
                out += self._ask(conv, "day_slot")
        return out

    def _not_done(self, conv, action, payload, result: OperationResult) -> list:
        m = conv.memory
        m.pending, m.pending_kind = [], None
        code = result.code or ""
        if result.outcome is Outcome.REFUSED:
            if code.startswith("DATE_") or code in ("BAD_DATE", "BAD_SLOT"):
                m.date = None
                return self._bad_day(conv, "date_sunday" if code == "DATE_IS_SUNDAY" else "date_window")
            if code in ("NOT_SERVICEABLE", "BAD_PINCODE"):
                m.pincode, m.asked = None, "pincode"
                conv.move(S.COLLECTING)
                return [self._say(conv, "not_serviceable", pincode=payload["pincode"])]
            if code in ("BAD_ADDRESS", "INVALID_PAYLOAD") and action is Action.ADDRESS:
                m.line1 = None
                return self._ask(conv, "line1")
        reply = self._say(conv, "unclear_write")
        self._handoff(conv, code or "WRITE_NOT_CONFIRMED")
        return [reply]

    # Replies

    def _say(self, conv, key: str, **values) -> tuple[str, str]:
        """Return the message for the customer and its masked copy for storage."""
        language = conv.language
        base = {"brand": conv.shipment["brand"], "item": conv.vault["item"],
                "amount": conv.shipment["cod_amount"],
                "contact": self._settings.support_contact or replies.CONTACT[language], **values}
        text = replies.render(key, language, **base)
        if "address" in base:
            base["address"] = "[ADDRESS]"
        if "pincode" in base:
            base["pincode"] = "[ADDRESS]"
        masked = replies.render(key, language, **base)
        if safety.promises_something(text):
            log.error("outgoing message blocked key=%s", key)
            return self._say(conv, "handoff") if key != "handoff" else ("", "")
        return text, masked

    def _summary(self, conv) -> tuple[str, str]:
        m = conv.memory
        if m.pending_kind == "not_ordered":
            return self._say(conv, "confirm_not_ordered")
        if m.pending_kind == "refused":
            return self._say(conv, "confirm_rto")
        lines = []
        for step in m.pending:
            payload = step["payload"]
            if step["action"] == Action.ADDRESS:
                lines.append(self._say(conv, "sum_address", address=_format_address(payload)))
            elif step["action"] == Action.PREPAID:
                lines.append(self._say(conv, "sum_payment"))
            else:
                lines.append(self._say(conv, "sum_reattempt", **self._when(conv, payload)))
        full, masked = (("\n".join(line[i] for line in lines)) for i in (0, 1))
        text = replies.render("confirm", conv.language, summary=full)
        return text, replies.render("confirm", conv.language, summary=masked)

    def _ask(self, conv, what: str) -> list:
        conv.memory.asked = what
        conv.move(S.COLLECTING)
        values = {}
        if what in ("day_slot", "day"):
            values["options"] = self._dates(conv, self._open_days())
        if what == "slot":
            if not conv.memory.date:
                return self._ask(conv, "day_slot")
            values["date"] = replies.say_date(date.fromisoformat(conv.memory.date), conv.language)
        if what == "city":
            values["pincode"] = conv.memory.pincode
        return [self._say(conv, f"ask_{what}", **values)]

    def _bad_day(self, conv, key: str) -> list:
        conv.memory.asked = "day"
        conv.move(S.COLLECTING)
        return [self._say(conv, key, options=self._dates(conv, self._open_days()))]

    def _booked(self, conv) -> tuple[str, str]:
        return self._say(conv, "already_booked", **self._when(conv, conv.memory.booked))

    def _when(self, conv, booking: dict) -> dict:
        return {"date": replies.say_date(date.fromisoformat(booking["date"]), conv.language),
                "slot": replies.SLOTS[conv.language][booking["slot"]]}

    def _open_days(self) -> list[date]:
        today, hour = self._today(), self._now().hour
        days = [today + timedelta(days=i) for i in range(BOOKING_WINDOW_DAYS + 1)]
        return [d for d in days if d.weekday() != SUNDAY and (d != today or hour < SLOT_ENDS["evening"])]

    def _dates(self, conv, days) -> str:
        return "; ".join(replies.say_date(d, conv.language) for d in days)

    def _miss(self, conv) -> list | None:
        """Count a failed exchange. After the limit, a person takes over."""
        conv.memory.misses += 1
        if conv.memory.misses >= self._settings.max_misses:
            return self._handoff(conv, "RETRY_LIMIT")
        if conv.state is S.VALIDATING:
            conv.move(S.COLLECTING)
        return None

    def _handoff(self, conv, code: str) -> list:
        conv.memory.pending, conv.memory.pending_kind = [], None
        conv.move(S.HUMAN)
        self._event(conv, "NEEDS_HUMAN", code=code)
        return [self._say(conv, "handoff")]

    # Storage

    def _today(self) -> date:
        return self._now().date()

    def _load(self, conversation_id: str) -> Conversation:
        row = self._db.one("SELECT * FROM conversations WHERE id=?", (conversation_id,))
        if row is None:
            raise NotFound("conversation")
        shipment = self._db.one("SELECT * FROM shipments WHERE tenant_id=? AND awb=?", (row["tenant_id"], row["awb"]))
        items = json.loads(shipment["items_json"])
        vault = {"name": self._secret(row["tenant_id"], row["awb"], "[CUSTOMER_NAME]") or "",
                 "address": self._secret(row["tenant_id"], row["awb"], "[ADDRESS]") or {},
                 "item": ", ".join(str(i.get("name")) for i in items[:2]) or shipment["awb"]}
        return Conversation(row, shipment, Memory(**self._cipher.open(row["slots_enc"])),
                            self._brands.get(shipment["brand"]), vault)

    def _secret(self, tenant_id, awb, token):
        row = self._db.one("SELECT value_enc FROM pii_vault WHERE tenant_id=? AND awb=? AND token=?", (tenant_id, awb, token))
        return self._cipher.open(row["value_enc"]) if row else None

    def _original(self, tenant_id, awb, message_id) -> str:
        return self._secret(tenant_id, awb, f"message:{message_id}")

    def _customer_opted_out(self, tenant_id, awb) -> bool:
        return self._db.one("SELECT 1 FROM opt_outs WHERE tenant_id=? AND phone_tag=?",
                            (tenant_id, self._phone_tag(tenant_id, awb))) is not None

    def _phone_tag(self, tenant_id, awb) -> str:
        return self._cipher.tag(f"phone:{self._secret(tenant_id, awb, '[PHONE]')}")

    def _vault(self, conv, token, value, tx=None) -> None:
        def put(tx):
            tx.execute("INSERT INTO pii_vault (tenant_id, awb, token, value_enc) VALUES (?,?,?,?)"
                       " ON CONFLICT DO UPDATE SET value_enc=excluded.value_enc",
                       (conv.tenant_id, conv.awb, token, self._cipher.seal(value)))
        if tx is not None:
            put(tx)
        else:
            with self._db.transaction() as own:
                put(own)

    def _event(self, conv, event_type: str, **metadata) -> None:
        with self._db.transaction() as tx:
            add_event(tx, conv.tenant_id, conv.awb, event_type, actor="agent", conversation_id=conv.id, **metadata)

    def _add_message(self, tx, conv, sender, text, masked, *, reply_to=None, dedupe_key=None, at=None) -> str:
        message_id = uuid.uuid4().hex
        tx.execute("INSERT INTO messages (id, conversation_id, sender, masked_text, reply_to, dedupe_key, at, created_at)"
                   " VALUES (?,?,?,?,?,?,?,?)",
                   (message_id, conv.id, sender, masked, reply_to, dedupe_key, at or time.time(), utcnow()))
        self._vault(conv, f"message:{message_id}", text, tx)
        if sender != "customer":  # a chat on a real phone: app/phone_chat.py sends it from here
            tx.execute("INSERT INTO phone_outbox (message_id, conversation_id) SELECT ?, conversation_id"
                       " FROM phone_contacts WHERE conversation_id=? LIMIT 1", (message_id, conv.id))
        return message_id

    def _store_inbound(self, conv, text, u, message_id, arrived) -> str:
        masked, tokens = safety.mask(text, name=conv.vault["name"], spans=u.spans)
        with self._db.transaction() as tx:
            stored = self._add_message(tx, conv, "customer", text, masked, at=arrived,
                                       dedupe_key=f"{conv.id}:{message_id}" if message_id else None)
            if tokens:
                add_event(tx, conv.tenant_id, conv.awb, "PII_MASKED", conversation_id=conv.id, tokens=tokens)
            if u.spoken:
                tx.execute("INSERT INTO voice_notes VALUES (?)", (stored,))
                add_event(tx, conv.tenant_id, conv.awb, "VOICE_NOTE_READ", actor="customer", conversation_id=conv.id,
                          language=u.language)
        return stored

    def _repeated(self, conv, text, message_id, arrived) -> list[str] | None:
        """The stored reply if this message was already handled, otherwise None."""
        if message_id:
            row = self._db.one("SELECT id FROM messages WHERE dedupe_key=?", (f"{conv.id}:{message_id}",))
            if row is None:
                return None
        else:
            # The evaluation contract has no message id. The same text counts as a repeat only if
            # it was sent before our reply existed: a second "yes" may answer a new question.
            row = self._db.one("SELECT id FROM messages WHERE conversation_id=? AND sender='customer'"
                               " ORDER BY rowid DESC LIMIT 1", (conv.id,))
            if row is None or self._original(conv.tenant_id, conv.awb, row["id"]) != text:
                return None
        answers = self._db.all("SELECT id, at FROM messages WHERE reply_to=? ORDER BY rowid", (row["id"],))
        if not message_id and (not answers or arrived > answers[-1]["at"]):
            return None
        return [self._original(conv.tenant_id, conv.awb, a["id"]) for a in answers]

    def _answers(self, conv, inbound) -> list[str]:
        return [self._original(conv.tenant_id, conv.awb, a["id"]) for a in self._db.all(
            "SELECT id FROM messages WHERE reply_to=? ORDER BY rowid", (inbound,))]

    def _stamp(self, minutes: int = 0) -> str:
        """Agent time in the format that `utcnow` stores, so that text comparison works."""
        moment = self._now() + timedelta(minutes=minutes)
        return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")

    def _next_deadline(self, conv) -> str | None:
        if conv.owner or conv.state not in _WAITING or conv.memory.booked:
            return None
        return self._stamp(conv.brand.handoff_after_minutes if conv.reminder_sent else conv.brand.reminder_after_minutes)

    def _save(self, conv, sent=(), *, reply_to=None, events=(), actor="agent") -> None:
        conv.deadline_at = self._next_deadline(conv)
        with self._db.transaction() as tx:
            updated = tx.execute(
                "UPDATE conversations SET state=?, language=?, owner=?, slots_enc=?, reminder_sent=?, deadline_at=?,"
                " version=version+1, updated_at=?"
                " WHERE id=? AND version=?",
                (conv.state, conv.language, conv.owner, self._cipher.seal(vars(conv.memory)), conv.reminder_sent,
                 conv.deadline_at, utcnow(),
                 conv.id, conv.version)).rowcount
            if updated != 1:
                raise RuntimeError("conversation changed elsewhere")
            for text, masked in sent:
                self._add_message(tx, conv, "agent", text, masked, reply_to=reply_to)
            for event_type, metadata in events:
                add_event(tx, conv.tenant_id, conv.awb, event_type, actor=actor, conversation_id=conv.id, **metadata)
        conv.version += 1


def _join(parts: list) -> tuple[str, str]:
    parts = [p for p in parts if p[0]]
    return "\n".join(p[0] for p in parts), "\n".join(p[1] for p in parts)


def _without(u: Understanding, intent: Intent) -> Understanding:
    return replace(u, intents=u.intents - {intent})


def _format_address(payload: dict) -> str:
    landmark = f" ({payload['landmark']})" if payload.get("landmark") else ""
    return f"{payload['line1']}{landmark}, {payload['city']} {payload['pincode']}"
