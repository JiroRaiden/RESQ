"""A real WhatsApp number, through Meta's Cloud API. Off until all four settings are present.

Incoming: Meta's signed request is stored, answered at once, and handled afterwards in order.
Outgoing: the agent writes each message for a linked chat to an outbox in its own transaction;
this module sends them. Meta has no key against duplicates, so a send whose answer was lost is
marked UNKNOWN and not repeated.

The sandbox gives every parcel the same phone number, so a phone cannot be matched to a parcel.
Whoever writes first, or writes START, therefore gets a new test parcel of their own.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from app import nlu
from app.agent import Agent
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.llm import MAX_AUDIO, LanguageModel
from app.tenants import TMSGateway
from app.tms_client import TMSError

log = logging.getLogger("resq.whatsapp")

MAX_BODY = 3 * 1024 * 1024  # Meta's limit for one webhook request
WINDOW_S = 24 * 3600
MAX_ATTEMPTS = 5
STARTS_PER_HOUR = 30  # each new parcel uses the TMS request allowance
MEDIA_HOSTS = (".fbsbx.com", ".facebook.com", ".whatsapp.net")  # the only hosts that may see the token
_START = re.compile(r"start(?: (english|hindi|hinglish|tamil))?[.!]?", re.I)
_LANGUAGES = {"english": "en", "hindi": "hi", "hinglish": "hinglish", "tamil": "ta"}
_PROGRESS = ("SENT", "DELIVERED", "READ")


class _TryLater(Exception):
    pass


class WhatsApp:
    def __init__(self, settings: Settings, db: Database, cipher: Cipher, gateway: TMSGateway, agent: Agent,
                 llm: LanguageModel, desk: Callable[[], Awaitable[str]], transport: httpx.AsyncBaseTransport | None = None):
        self._settings, self._db, self._cipher, self._gateway = settings, db, cipher, gateway
        self._agent, self._llm, self._desk = agent, llm, desk
        self._base = settings.whatsapp_api_base.rstrip("/")
        self._http = httpx.AsyncClient(timeout=15, transport=transport,
                                       headers={"Authorization": f"Bearer {settings.whatsapp_token}"})
        self._busy: set[str] = set()  # contacts and conversations with a running task
        self._tasks: set[asyncio.Task] = set()
        with db.transaction() as tx:  # the process stopped during these requests
            tx.execute("UPDATE whatsapp_outbox SET state='UNKNOWN', code='RESTARTED' WHERE state='SENDING'")

    @property
    def enabled(self) -> bool:
        return self._settings.whatsapp_enabled

    # Meta's requests

    def verified(self, mode: str, token: str) -> bool:
        return mode == "subscribe" and hmac.compare_digest(token.encode(), self._settings.whatsapp_verify_token.encode())

    def signature_ok(self, raw: bytes, header: str) -> bool:
        expected = "sha256=" + hmac.new(self._settings.whatsapp_app_secret.encode(), raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(header.encode(), expected.encode())

    def accept(self, body: dict) -> None:
        """Store what arrived. Anything malformed or meant for another number is skipped."""
        for entry in _list(body, "entry"):
            for change in _list(entry, "changes"):
                value = change.get("value")
                if change.get("field") != "messages" or not isinstance(value, dict):
                    continue
                if (value.get("metadata") or {}).get("phone_number_id") != self._settings.whatsapp_phone_number_id:
                    continue
                for item, store in [(m, self._store) for m in _list(value, "messages")] + [
                        (s, self._delivery) for s in _list(value, "statuses")]:
                    try:
                        store(item)
                    except (KeyError, TypeError, ValueError, AttributeError) as exc:
                        log.warning("skipped malformed whatsapp item error=%s", type(exc).__name__)

    def _store(self, message: dict) -> None:
        kind = message["type"]
        if kind in ("reaction", "system"):
            return
        # A person with a WhatsApp username may be known by an id only.
        number, user = message.get("from"), message.get("from_user_id")
        if not number and not user:
            raise KeyError("from")
        address = {"to": f"+{int(number)}"} if number else {"recipient": str(user)}
        contact = self._cipher.tag(f"whatsapp:{user or number}")
        content = {"kind": "other"}
        if kind == "text":
            content = {"kind": "text", "text": str(message["text"]["body"])}
        elif kind == "audio":
            content = {"kind": "voice", "media": str(message["audio"]["id"])}
        now = time.time()
        sent_at = min(float(message["timestamp"]), now)
        with self._db.transaction() as tx:
            new = tx.execute("INSERT OR IGNORE INTO whatsapp_inbox (id, contact, payload_enc, state, next_at, received_at)"
                             " VALUES (?,?,?,'NEW',?,?)", (str(message["id"]), contact, self._cipher.seal(content), now, now)).rowcount
            if new:
                tx.execute("INSERT INTO whatsapp_contacts (contact, address_enc, last_inbound_at) VALUES (?,?,?)"
                           " ON CONFLICT DO UPDATE SET address_enc=excluded.address_enc,"
                           " last_inbound_at=MAX(last_inbound_at, excluded.last_inbound_at)",
                           (contact, self._cipher.seal(address), sent_at))

    def _delivery(self, status: dict) -> None:
        state = str(status["status"]).upper()
        with self._db.transaction() as tx:
            if state == "FAILED":
                code = str(((status.get("errors") or [{}])[0]).get("code", ""))[:12]
                tx.execute("UPDATE whatsapp_outbox SET state='FAILED', code=? WHERE wamid=?", (code, status["id"]))
            elif state in _PROGRESS:  # these can arrive out of order
                earlier = _PROGRESS[:_PROGRESS.index(state)]
                tx.execute(f"UPDATE whatsapp_outbox SET state=? WHERE wamid=? AND state IN ({','.join('?' * len(earlier))})",
                           (state, status["id"], *earlier))

    # Work, started by each webhook and repeated by a timer

    async def work(self) -> None:
        """Start whatever is due and not already running. Returns at once."""
        if not self.enabled:
            return
        now = time.time()
        for row in self._db.all("SELECT DISTINCT contact FROM whatsapp_inbox WHERE state='NEW' AND next_at<=?", (now,)):
            self._run(row["contact"], self._read_all(row["contact"]))
        for row in self._db.all("SELECT DISTINCT conversation_id FROM whatsapp_outbox WHERE state='PENDING' AND next_at<=?", (now,)):
            self._run(row["conversation_id"], self._send_all(row["conversation_id"]))

    def _run(self, key: str, work) -> None:
        if key in self._busy:
            work.close()
            return
        self._busy.add(key)

        async def guarded():
            try:
                await work
            except Exception as exc:
                log.error("whatsapp work failed error=%s", type(exc).__name__)
            finally:
                self._busy.discard(key)
        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def settle(self) -> None:
        """Wait until nothing that is due is left. For tests."""
        await self.work()
        while self._tasks:
            await asyncio.wait(self._tasks)
            await asyncio.sleep(0)  # lets finished tasks leave the set
            await self.work()

    async def aclose(self) -> None:
        if self._tasks:
            _, late = await asyncio.wait(self._tasks, timeout=15)
            for task in late:  # stored messages are picked up again after the restart
                task.cancel()
            await asyncio.gather(*late, return_exceptions=True)
        await self._http.aclose()

    # Incoming

    async def _read_all(self, contact: str) -> None:
        while True:
            row = self._db.one("SELECT * FROM whatsapp_inbox WHERE contact=? AND state='NEW' ORDER BY rowid LIMIT 1", (contact,))
            if row is None or row["next_at"] > time.time():
                return
            try:
                state = await self._handle(contact, row["id"], self._cipher.open(row["payload_enc"]))
            except (TMSError, _TryLater, httpx.HTTPError) as exc:
                attempts = row["attempts"] + 1
                if attempts < MAX_ATTEMPTS:
                    with self._db.transaction() as tx:
                        tx.execute("UPDATE whatsapp_inbox SET attempts=?, next_at=? WHERE id=?",
                                   (attempts, time.time() + 10 * attempts, row["id"]))
                    return
                log.error("whatsapp message given up error=%s", type(exc).__name__)
                state = "FAILED"
            except Exception as exc:
                log.error("whatsapp message failed error=%s", type(exc).__name__)
                state = "FAILED"
            with self._db.transaction() as tx:
                tx.execute("UPDATE whatsapp_inbox SET state=?, payload_enc=NULL WHERE id=?", (state, row["id"]))
            await self.work()  # send the reply now, not at the next tick

    async def _handle(self, contact: str, message_id: str, content: dict) -> str:
        chat = self._db.one("SELECT c.id, c.state FROM whatsapp_contacts w JOIN conversations c ON c.id=w.conversation_id"
                            " WHERE w.contact=?", (contact,))
        text = content.get("text", "")
        start = _START.fullmatch(text.strip())
        if chat is None or start:
            if chat is None and nlu.is_stop(text):
                return "IGNORED"
            return await self._start(contact, chat and chat["id"], _LANGUAGES.get((start and start[1] or "").lower())
                                     or nlu.detect_language(text) or "en")
        if chat["state"] == "OPTED_OUT":  # nothing is read, and no recording is fetched
            return "IGNORED"
        if content["kind"] == "voice" and self._llm.can_hear:
            audio, mime_type = await self._recording(content["media"])
            text = await self._llm.write_down(audio, mime_type, conversation_id=chat["id"]) if audio else None
            if text:
                await self._agent.receive(chat["id"], text, message_id=message_id, spoken=True)
            else:
                await self._agent.receive_unreadable(chat["id"], "voice", message_id=message_id)
        elif content["kind"] == "text" and text.strip():
            await self._agent.receive(chat["id"], text, message_id=message_id)
        else:
            await self._agent.receive_unreadable(chat["id"], "other", message_id=message_id)
        return "DONE"

    async def _start(self, contact: str, old: str | None, language: str) -> str:
        if not self._settings.enable_simulator:
            return "IGNORED"  # test parcels are off
        recent = self._db.one("SELECT COUNT(*) FROM whatsapp_inbox WHERE state='STARTED' AND received_at>?", (time.time() - 3600,))[0]
        if recent >= STARTS_PER_HOUR:
            log.warning("too many new whatsapp test parcels")
            return "IGNORED"
        tenant = await self._desk()
        parcel = await self._gateway.client(tenant).create_sandbox_ndr("CUSTOMER_NOT_REACHABLE", language, "Demo Customer")
        # All sandbox parcels share one phone number, so another tester's STOP must not silence this one.
        conversation_id, _ = await self._agent.start(tenant, parcel["awb"], respect_customer_opt_out=False)
        with self._db.transaction() as tx:
            tx.execute("UPDATE whatsapp_contacts SET conversation_id=? WHERE contact=?", (conversation_id, contact))
            tx.execute("INSERT OR IGNORE INTO whatsapp_outbox (message_id, conversation_id) SELECT id, conversation_id FROM messages"
                       " WHERE conversation_id=? AND sender='agent' ORDER BY rowid", (conversation_id,))
        if old:
            await self._agent.replace_chat(old)
        return "STARTED"

    async def _recording(self, media_id: str) -> tuple[bytes | None, str]:
        """The voice note, held in memory only. None if it is gone, refused or too large."""
        if not re.fullmatch(r"\w{1,64}", media_id):
            return None, ""
        response = await self._http.get(f"{self._base}/{media_id}", params={"phone_number_id": self._settings.whatsapp_phone_number_id})
        if (about := _usable(response, "media")) is None or int(about.get("file_size") or 0) > MAX_AUDIO:
            return None, ""
        url = urlsplit(str(about.get("url")))
        if url.scheme != "https" or not (url.hostname or "").endswith(MEDIA_HOSTS):
            log.error("whatsapp media on an unexpected host")
            return None, ""
        data = bytearray()
        async with self._http.stream("GET", url.geturl()) as answer:
            if answer.status_code != 200:
                raise _TryLater
            async for chunk in answer.aiter_bytes():
                data += chunk
                if len(data) > MAX_AUDIO:
                    return None, ""
        return bytes(data), str(about.get("mime_type") or "")

    # Outgoing

    async def _send_all(self, conversation_id: str) -> None:
        while row := self._db.one("SELECT * FROM whatsapp_outbox WHERE conversation_id=? AND state='PENDING'"
                                  " ORDER BY rowid LIMIT 1", (conversation_id,)):
            if row["next_at"] > time.time():
                return  # later messages wait, so the order stays right
            await self._send(row)

    async def _send(self, row) -> None:
        contact = self._db.one("SELECT * FROM whatsapp_contacts WHERE conversation_id=?", (row["conversation_id"],))
        if contact is None:
            return self._mark(row, "FAILED", code="CHAT_REPLACED")
        if time.time() - contact["last_inbound_at"] >= WINDOW_S:
            return self._mark(row, "FAILED", code="WINDOW_CLOSED")
        secret = self._db.one("SELECT v.value_enc FROM pii_vault v JOIN conversations c ON c.tenant_id=v.tenant_id AND c.awb=v.awb"
                              " WHERE c.id=? AND v.token=?", (row["conversation_id"], f"message:{row['message_id']}"))
        text = self._cipher.open(secret["value_enc"])
        self._mark(row, "SENDING")
        try:
            response = await self._http.post(
                f"{self._base}/{self._settings.whatsapp_phone_number_id}/messages",
                json={"messaging_product": "whatsapp", "recipient_type": "individual", **self._cipher.open(contact["address_enc"]),
                      "type": "text", "text": {"preview_url": False, "body": text}})
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            return self._again(row, "NO_CONNECTION")  # it never left
        except httpx.HTTPError:
            return self._mark(row, "UNKNOWN", code="ANSWER_LOST")
        if response.status_code == 429:
            return self._again(row, "RATE_LIMITED")
        if response.status_code >= 500:
            return self._mark(row, "UNKNOWN", code=str(response.status_code))
        try:
            body = response.json()
            if response.status_code == 200:
                return self._mark(row, "SENT", wamid=body["messages"][0]["id"])
            code = str(body["error"]["code"])[:12]
        except (ValueError, KeyError, IndexError, TypeError):
            if response.status_code == 200:
                return self._mark(row, "UNKNOWN", code="ANSWER_UNREADABLE")
            code = str(response.status_code)
        log.warning("whatsapp refused a message code=%s", code)
        self._mark(row, "FAILED", code=code)

    def _again(self, row, code: str) -> None:
        attempts = row["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            return self._mark(row, "FAILED", code=code)
        with self._db.transaction() as tx:
            tx.execute("UPDATE whatsapp_outbox SET state='PENDING', code=?, attempts=?, next_at=? WHERE message_id=?",
                       (code, attempts, time.time() + 5 * attempts, row["message_id"]))

    def _mark(self, row, state: str, *, wamid: str | None = None, code: str | None = None) -> None:
        with self._db.transaction() as tx:
            tx.execute("UPDATE whatsapp_outbox SET state=?, wamid=?, code=? WHERE message_id=?", (state, wamid, code, row["message_id"]))


def _usable(response: httpx.Response, what: str) -> dict | None:
    """The JSON answer, or None if asking again cannot help."""
    if response.status_code == 429 or response.status_code >= 500:
        raise _TryLater
    if response.status_code != 200:
        log.warning("whatsapp refused %s status=%s", what, response.status_code)
        return None
    try:
        body = response.json()
    except json.JSONDecodeError:
        raise _TryLater from None
    return body if isinstance(body, dict) else None


def _list(source: dict, key: str) -> list[dict]:
    items = source.get(key) if isinstance(source, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
