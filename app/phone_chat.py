"""Chats on real phones. WhatsApp and Telegram share everything here except how they talk to their provider.

Incoming messages are stored first and then handled in order, one phone at a time. Outgoing ones are
written by the agent to an outbox in its own transaction, and sent from there. Neither provider has a
key against duplicates, so a send whose answer was lost is marked UNKNOWN and not repeated.

The sandbox gives every parcel the same phone number, so a phone cannot be matched to a parcel.
Whoever writes first, or writes START, therefore gets a new test parcel of their own.
"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable

import httpx

from app import nlu
from app.agent import Agent
from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.llm import MAX_AUDIO, LanguageModel
from app.tenants import TMSGateway
from app.tms_client import TMSError

log = logging.getLogger("resq.phone")

MAX_ATTEMPTS = 5
STARTS_PER_HOUR = 30  # each new parcel uses the TMS request allowance
MESSAGES_PER_HOUR = 120  # from one phone; more are not read
_START = re.compile(r"/?start(?: (english|hindi|hinglish|tamil))?[.!]?", re.I)
_LANGUAGES = {"english": "en", "hindi": "hi", "hinglish": "hinglish", "tamil": "ta"}


class TryLater(Exception):
    pass


class PhoneChat:
    name: str  # also the first part of `contact`, which says whose chat it is
    window_s: float | None = None  # how long after the customer's last message free text is allowed

    def __init__(self, settings: Settings, db: Database, cipher: Cipher, gateway: TMSGateway, agent: Agent,
                 llm: LanguageModel, desk: Callable[[], Awaitable[str]], http: httpx.AsyncClient):
        self._settings, self._db, self._cipher, self._gateway = settings, db, cipher, gateway
        self._agent, self._llm, self._desk, self._http = agent, llm, desk, http
        self._busy: set[str] = set()  # contacts and conversations with a running task
        self._tasks: set[asyncio.Task] = set()
        with db.transaction() as tx:  # the process stopped during these requests
            tx.execute("UPDATE phone_outbox SET state='UNKNOWN', code='RESTARTED' WHERE state='SENDING'")

    # What each provider fills in

    @property
    def enabled(self) -> bool:
        raise NotImplementedError

    async def _recording(self, content: dict) -> tuple[bytes | None, str]:
        """The voice note and its type, held in memory only. None if it is gone, refused or too large."""
        raise NotImplementedError

    async def _post(self, address: dict, text: str) -> httpx.Response:
        raise NotImplementedError

    def _sent_id(self, body: dict) -> str:
        """The provider's id of a message it accepted. Raises KeyError and its kin if there is none."""
        raise NotImplementedError

    def _refusal(self, body: dict) -> str:
        """The provider's error code."""
        raise NotImplementedError

    # Storing what arrived

    def _keep(self, person: str, message_id: str, content: dict, address: dict, sent_at: float) -> None:
        contact = f"{self.name}:{self._cipher.tag(f'{self.name}:{person}')}"
        now = time.time()
        with self._db.transaction() as tx:
            recent = tx.execute("SELECT COUNT(*) FROM phone_inbox WHERE contact=? AND received_at>?", (contact, now - 3600)).fetchone()[0]
            if recent >= MESSAGES_PER_HOUR:
                log.warning("too many %s messages from one phone", self.name)
                return
            new = tx.execute("INSERT OR IGNORE INTO phone_inbox (id, contact, payload_enc, state, next_at, received_at)"
                             " VALUES (?,?,?,'NEW',?,?)", (message_id, contact, self._cipher.seal(content), now, now)).rowcount
            if new:
                tx.execute("INSERT INTO phone_contacts (contact, address_enc, last_inbound_at) VALUES (?,?,?)"
                           " ON CONFLICT DO UPDATE SET address_enc=excluded.address_enc,"
                           " last_inbound_at=MAX(last_inbound_at, excluded.last_inbound_at)",
                           (contact, self._cipher.seal(address), min(sent_at, now)))

    # Work, started when a message arrives and repeated by a timer

    async def work(self) -> None:
        """Start whatever is due and not already running. Returns at once."""
        if not self.enabled:
            return
        now = time.time()
        for row in self._db.all("SELECT DISTINCT contact FROM phone_inbox WHERE state='NEW' AND next_at<=? AND contact LIKE ?",
                                (now, f"{self.name}:%")):
            self._run(row["contact"], self._read_all(row["contact"]))
        for row in self._db.all("SELECT DISTINCT o.conversation_id FROM phone_outbox o LEFT JOIN phone_contacts c USING (conversation_id)"
                                " WHERE o.state='PENDING' AND o.next_at<=? AND (c.contact IS NULL OR c.contact LIKE ?)", (now, f"{self.name}:%")):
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
                log.error("%s work failed error=%s", self.name, type(exc).__name__)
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
            row = self._db.one("SELECT * FROM phone_inbox WHERE contact=? AND state='NEW' ORDER BY rowid LIMIT 1", (contact,))
            if row is None or row["next_at"] > time.time():
                return
            try:
                state = await self._handle(contact, row["id"], self._cipher.open(row["payload_enc"]))
            except (TMSError, TryLater, httpx.HTTPError) as exc:
                attempts = row["attempts"] + 1
                if attempts < MAX_ATTEMPTS:
                    with self._db.transaction() as tx:
                        tx.execute("UPDATE phone_inbox SET attempts=?, next_at=? WHERE id=?",
                                   (attempts, time.time() + 10 * attempts, row["id"]))
                    return
                log.error("%s message given up error=%s", self.name, type(exc).__name__)
                state = "FAILED"
            except Exception as exc:
                log.error("%s message failed error=%s", self.name, type(exc).__name__)
                state = "FAILED"
            with self._db.transaction() as tx:
                tx.execute("UPDATE phone_inbox SET state=?, payload_enc=NULL WHERE id=?", (state, row["id"]))
            await self.work()  # send the reply now, not at the next tick

    async def _handle(self, contact: str, message_id: str, content: dict) -> str:
        chat = self._db.one("SELECT c.id, c.state FROM phone_contacts w JOIN conversations c ON c.id=w.conversation_id"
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
            audio, mime_type = await self._recording(content)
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
        recent = self._db.one("SELECT COUNT(*) FROM phone_inbox WHERE state='STARTED' AND received_at>?", (time.time() - 3600,))[0]
        if recent >= STARTS_PER_HOUR:
            log.warning("too many new test parcels")
            return "IGNORED"
        tenant = await self._desk()
        parcel = await self._gateway.client(tenant).create_sandbox_ndr("CUSTOMER_NOT_REACHABLE", language, "Demo Customer")
        # All sandbox parcels share one phone number, so another tester's STOP must not silence this one.
        conversation_id, _ = await self._agent.start(tenant, parcel["awb"], respect_customer_opt_out=False)
        with self._db.transaction() as tx:
            tx.execute("UPDATE phone_contacts SET conversation_id=? WHERE contact=?", (conversation_id, contact))
            tx.execute("INSERT OR IGNORE INTO phone_outbox (message_id, conversation_id) SELECT id, conversation_id FROM messages"
                       " WHERE conversation_id=? AND sender='agent' ORDER BY rowid", (conversation_id,))
        if old:
            await self._agent.replace_chat(old)
        return "STARTED"

    async def _download(self, request: httpx.Request) -> bytes | None:
        data = bytearray()
        answer = await self._http.send(request, stream=True)
        try:
            if answer.status_code != 200:
                raise TryLater
            async for chunk in answer.aiter_bytes():
                data += chunk
                if len(data) > MAX_AUDIO:
                    return None
        finally:
            await answer.aclose()
        return bytes(data)

    # Outgoing

    async def _send_all(self, conversation_id: str) -> None:
        while row := self._db.one("SELECT * FROM phone_outbox WHERE conversation_id=? AND state='PENDING'"
                                  " ORDER BY rowid LIMIT 1", (conversation_id,)):
            if row["next_at"] > time.time():
                return  # later messages wait, so the order stays right
            await self._send(row)

    async def _send(self, row) -> None:
        contact = self._db.one("SELECT * FROM phone_contacts WHERE conversation_id=?", (row["conversation_id"],))
        if contact is None:
            return self._mark(row, "FAILED", code="CHAT_REPLACED")
        if self.window_s and time.time() - contact["last_inbound_at"] >= self.window_s:
            return self._mark(row, "FAILED", code="WINDOW_CLOSED")
        secret = self._db.one("SELECT v.value_enc FROM pii_vault v JOIN conversations c ON c.tenant_id=v.tenant_id AND c.awb=v.awb"
                              " WHERE c.id=? AND v.token=?", (row["conversation_id"], f"message:{row['message_id']}"))
        text = self._cipher.open(secret["value_enc"])
        self._mark(row, "SENDING")
        try:
            response = await self._post(self._cipher.open(contact["address_enc"]), text)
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
                return self._mark(row, "SENT", provider_id=self._sent_id(body))
            code = self._refusal(body)[:12]
        except (ValueError, KeyError, IndexError, TypeError):
            if response.status_code == 200:
                return self._mark(row, "UNKNOWN", code="ANSWER_UNREADABLE")
            code = str(response.status_code)
        log.warning("%s refused a message code=%s", self.name, code)
        self._mark(row, "FAILED", code=code)

    def _again(self, row, code: str) -> None:
        attempts = row["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            return self._mark(row, "FAILED", code=code)
        with self._db.transaction() as tx:
            tx.execute("UPDATE phone_outbox SET state='PENDING', code=?, attempts=?, next_at=? WHERE message_id=?",
                       (code, attempts, time.time() + 5 * attempts, row["message_id"]))

    def _mark(self, row, state: str, *, provider_id: str | None = None, code: str | None = None) -> None:
        with self._db.transaction() as tx:
            tx.execute("UPDATE phone_outbox SET state=?, provider_id=?, code=? WHERE message_id=?", (state, provider_id, code, row["message_id"]))


def usable(response: httpx.Response, what: str) -> dict | None:
    """The JSON answer, or None if asking again cannot help."""
    if response.status_code == 429 or response.status_code >= 500:
        raise TryLater
    if response.status_code != 200:
        log.warning("provider refused %s status=%s", what, response.status_code)
        return None
    try:
        body = response.json()
    except json.JSONDecodeError:
        raise TryLater from None
    return body if isinstance(body, dict) else None
