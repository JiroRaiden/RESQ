"""HTTP routes of the operations console, the customer simulator, and the voice and WhatsApp webhooks."""

import hmac
import json
import time
from collections import deque
from datetime import date
from typing import Annotated, Literal
from urllib.parse import parse_qsl

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.agent import NotFound
from app.board import STATUSES
from app.db import add_event
from app.llm import MAX_AUDIO
from app.operations import Action
from app.whatsapp import MAX_BODY

COOKIE = "resq_session"
SESSION_S = 12 * 3600
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost"}
_failures: deque[float] = deque()  # recent wrong passwords, for the whole process


def _is_local(request: Request) -> bool:
    """A direct request from this machine. The host name check stops DNS rebinding."""
    return (request.client is not None and request.client.host in LOCAL_HOSTS and request.url.hostname in LOCAL_HOSTS
            and "x-forwarded-for" not in request.headers and "forwarded" not in request.headers)


def operator(request: Request) -> str:
    services = request.app.state.services
    try:
        session = services.cipher.open(request.cookies.get(COOKIE, "").encode())
        if session["kind"] == "operator" and session["until"] > time.time():
            if services.settings.console_password or _is_local(request):
                return session["name"]
    except (InvalidToken, KeyError, TypeError, ValueError):
        pass
    raise HTTPException(401, "SIGN_IN")


Operator = Annotated[str, Depends(operator)]
ConversationId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class SignIn(BaseModel):
    name: str = Field(min_length=1, max_length=40, pattern=r"^[^\W\d_][\w .'-]*$")
    password: str = Field("", max_length=200, repr=False)


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    message_id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")


class OperatorAction(BaseModel):
    action: Literal["reattempt", "address", "payment-mode", "rto"]
    payload: dict = {}


class TakeOver(BaseModel):
    replace_owner: bool = False


class Settle(BaseModel):
    applied: bool


class Outreach(BaseModel):
    awb: str | None = Field(None, max_length=64)
    tenant_id: str | None = Field(None, max_length=16)
    count: int = Field(1, ge=1, le=10)


class NewCustomer(BaseModel):
    reason: Literal["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "CUSTOMER_REFUSED", "COD_NOT_READY"]
    language: Literal["en", "hi", "hinglish", "ta"]


class CustomerText(BaseModel):
    text: str = Field(min_length=1, max_length=1000, pattern=r"\S")


class CallKey(BaseModel):
    digit: Literal["1", "9"]


def filters(reason: str = "", brand: str = "", language: str = "", awb: str = "",
            since: date | None = None, until: date | None = None) -> dict:
    return {"reason": reason, "brand": brand, "language": language, "awb": awb,
            "since": since and since.isoformat(), "until": until and until.isoformat()}


Filters = Annotated[dict, Depends(filters)]
public = APIRouter(prefix="/api")
console = APIRouter(prefix="/api/console", dependencies=[Depends(operator)])
simulator = APIRouter(prefix="/api/simulator", dependencies=[Depends(operator)])


# Session

@public.get("/session")
async def session(request: Request):
    services = request.app.state.services
    try:
        name = operator(request)
    except HTTPException:
        name = None
    return {"name": name, "needs_password": bool(services.settings.console_password),
            "available": bool(services.settings.console_password) or _is_local(request),
            "simulator": services.settings.enable_simulator, "voice_notes": services.llm.can_hear,
            "telegram": services.telegram.username if name else None}


@public.post("/session")
async def sign_in(body: SignIn, request: Request, response: Response):
    services = request.app.state.services
    password = services.settings.console_password
    if not password and not _is_local(request):
        raise HTTPException(403, "PASSWORD_NOT_CONFIGURED")
    now = time.monotonic()
    while _failures and _failures[0] < now - 60:
        _failures.popleft()
    if len(_failures) >= 10:
        raise HTTPException(429, "TOO_MANY_ATTEMPTS")
    if password and not hmac.compare_digest(password.encode(), body.password.encode()):
        _failures.append(now)
        raise HTTPException(401, "WRONG_PASSWORD")
    name = body.name.strip()
    token = services.cipher.seal({"kind": "operator", "name": name, "until": time.time() + SESSION_S}).decode()
    response.set_cookie(COOKIE, token, max_age=SESSION_S, httponly=True, samesite="strict",
                        secure=not _is_local(request))
    return {"name": name}


@public.delete("/session")
async def sign_out(response: Response):
    response.delete_cookie(COOKIE)
    return {}


# Queue and shipment

@console.get("/queue")
async def queue(request: Request, chosen: Filters, status: str | None = None, urgent: bool = False,
                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    if status is not None and status not in STATUSES:
        raise HTTPException(422, "UNKNOWN_STATUS")
    board = request.app.state.services.board
    return {**board.queue(chosen, status, offset, limit, urgent=urgent), "options": board.options()}


@console.get("/metrics")
async def metrics(request: Request, chosen: Filters):
    return request.app.state.services.board.metrics(chosen)


@console.get("/shipments/{tenant_id}/{awb}")
async def shipment(tenant_id: str, awb: str, request: Request):
    found = request.app.state.services.board.shipment(tenant_id, awb)
    if found is None:
        raise HTTPException(404, "NOT_FOUND")
    return found


@console.post("/shipments/{tenant_id}/{awb}/reveal")
async def record_reveal(tenant_id: str, awb: str, request: Request, name: Operator):
    """Personal data is masked on screen until someone asks for it, and that is recorded."""
    services = request.app.state.services
    found = services.board.shipment(tenant_id, awb, reveal=True)
    if found is None:
        raise HTTPException(404, "NOT_FOUND")
    with services.db.transaction() as tx:
        add_event(tx, tenant_id, awb, "PERSONAL_DATA_VIEWED", actor=name, conversation_id=found["conversation_id"])
    return found


@console.get("/shipments/{tenant_id}/{awb}/tms")
async def read_tms(tenant_id: str, awb: str, request: Request):
    """What the TMS holds right now, without the address."""
    try:
        client = request.app.state.services.gateway.client(tenant_id)
    except KeyError:
        raise HTTPException(404, "NOT_FOUND") from None
    body = await client.get_shipment(awb, fresh=True)
    return {k: body.get(k) for k in ("status", "next_attempt", "payment_mode", "opted_out")} | {
        "events": [{"at": e.get("at") or e.get("ts") or e.get("timestamp"), "event": e.get("event")} for e in body.get("timeline") or []]}


@console.post("/sync")
async def sync(request: Request):
    services = request.app.state.services
    return {"new": await services.ingestor.poll(await services.desk())}


@console.post("/outreach")
async def outreach(body: Outreach, request: Request):
    """Send opening messages to one parcel, or to the few most worth saving that were never contacted."""
    services = request.app.state.services
    if body.awb:
        chosen = [(body.tenant_id or await services.desk(), body.awb)]
    else:
        tenant = await services.desk()
        chosen = [(tenant, awb) for awb in services.board.to_contact(tenant, body.count)]
    started = [(await services.agent.start(tenant, awb))[0] for tenant, awb in chosen]
    return {"started": len(started)}


# Human takeover

@console.post("/conversations/{conversation_id}/take-over")
async def take_over(conversation_id: ConversationId, body: TakeOver, request: Request, name: Operator):
    await request.app.state.services.agent.take_over(conversation_id, name, replace_owner=body.replace_owner)
    return {}


@console.post("/conversations/{conversation_id}/resume")
async def resume(conversation_id: ConversationId, request: Request, name: Operator):
    await request.app.state.services.agent.resume(conversation_id, name)
    return {}


@console.post("/conversations/{conversation_id}/close")
async def close(conversation_id: ConversationId, request: Request, name: Operator):
    await request.app.state.services.agent.close(conversation_id, name)
    return {}


@console.post("/conversations/{conversation_id}/reply")
async def reply(conversation_id: ConversationId, body: Reply, request: Request, name: Operator):
    await request.app.state.services.agent.reply_as(conversation_id, name, body.text, message_id=body.message_id)
    return {}


@console.post("/conversations/{conversation_id}/action")
async def act(conversation_id: ConversationId, body: OperatorAction, request: Request, name: Operator):
    result = await request.app.state.services.agent.act_as(conversation_id, name, Action(body.action), body.payload)
    return {"outcome": result.outcome, "code": result.code}


@console.post("/operations/{operation_id}/settle")
async def settle(operation_id: ConversationId, body: Settle, request: Request, name: Operator):
    result = await request.app.state.services.operations.resolve(operation_id, applied=body.applied, actor=name)
    return {"outcome": result.outcome, "code": result.code, "state": result.state}


# Customer simulator. It takes the same path as a real incoming message.

@simulator.post("/customers")
async def new_customer(body: NewCustomer, request: Request):
    services = request.app.state.services
    tenant = await services.desk()
    created = await services.gateway.client(tenant).create_sandbox_ndr(body.reason, body.language, "Demo Customer")
    # All sandbox parcels share one phone number, so an earlier STOP must not silence this one.
    conversation_id, _ = await services.agent.start(tenant, created["awb"], respect_customer_opt_out=False)
    return {"tenant_id": tenant, "awb": created["awb"], "conversation_id": conversation_id}


@simulator.post("/conversations/{conversation_id}/messages")
async def customer_says(conversation_id: ConversationId, body: CustomerText, request: Request):
    return {"messages": await request.app.state.services.agent.receive(conversation_id, body.text)}


@simulator.post("/conversations/{conversation_id}/voice")
async def customer_speaks(conversation_id: ConversationId, request: Request):
    """The body is the recording. It is read once by the model and not stored."""
    services = request.app.state.services
    if not services.llm.can_hear:
        raise HTTPException(409, "VOICE_NOTES_OFF")
    if services.db.one("SELECT 1 FROM conversations WHERE id=?", (conversation_id,)) is None:
        raise HTTPException(404, "NOT_FOUND")
    audio = await _body(request, MAX_AUDIO)
    text = await services.llm.write_down(audio, request.headers.get("content-type", ""), conversation_id=conversation_id)
    if text:
        return {"heard": True, "messages": await services.agent.receive(conversation_id, text, spoken=True)}
    return {"heard": False, "messages": await services.agent.receive_unreadable(conversation_id, "voice")}


@simulator.post("/conversations/{conversation_id}/skip-wait")
async def skip_wait(conversation_id: ConversationId, request: Request):
    return {"acted": await request.app.state.services.agent.follow_up(only=conversation_id)}


@simulator.post("/calls/{call_id}/key")
async def press_key(call_id: ConversationId, body: CallKey, request: Request):
    services = request.app.state.services
    if services.db.one("SELECT 1 FROM voice_calls WHERE id=? AND simulated=1", (call_id,)) is None:
        raise HTTPException(404, "NOT_FOUND")
    await services.agent.call_answered(call_id, body.digit)
    return {}


# Webhooks. Each checks the sender's signature before it reads anything.

async def _body(request: Request, limit: int) -> bytes:
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > limit:
            raise HTTPException(413, "TOO_LARGE")
    return bytes(raw)


@public.get("/whatsapp")
async def verify_whatsapp(request: Request):
    """Meta calls this once, when someone saves the webhook address in its dashboard."""
    whatsapp, asked = request.app.state.services.whatsapp, request.query_params
    if not whatsapp.enabled:
        raise HTTPException(404, "WHATSAPP_NOT_CONFIGURED")
    if not whatsapp.verified(asked.get("hub.mode", ""), asked.get("hub.verify_token", "")):
        raise HTTPException(403, "WRONG_VERIFY_TOKEN")
    return Response(asked.get("hub.challenge", "")[:200], media_type="text/plain")


@public.post("/whatsapp")
async def whatsapp_event(request: Request):
    whatsapp = request.app.state.services.whatsapp
    if not whatsapp.enabled:
        raise HTTPException(404, "WHATSAPP_NOT_CONFIGURED")
    raw = await _body(request, MAX_BODY)
    if not whatsapp.signature_ok(raw, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(403, "BAD_SIGNATURE")
    try:
        whatsapp.accept(json.loads(raw))
    except ValueError:
        raise HTTPException(400, "NOT_JSON") from None
    await whatsapp.work()  # only starts the work: Meta expects a quick answer
    return {}


@public.post("/voice/twilio/{call_id}")
async def twilio_answer(call_id: ConversationId, request: Request):
    services = request.app.state.services
    raw = await _body(request, 20_000)
    form = dict(parse_qsl(raw.decode("utf-8", "replace"), keep_blank_values=True))
    if not services.voice.signature_ok(call_id, form, request.headers.get("x-twilio-signature", "")):
        raise HTTPException(403, "BAD_SIGNATURE")
    if (digit := form.get("Digits", "")) in ("1", "9"):
        try:
            await services.agent.call_answered(call_id, digit)
        except NotFound:
            raise HTTPException(404, "NOT_FOUND") from None
    return Response("<Response><Hangup/></Response>", media_type="application/xml")
