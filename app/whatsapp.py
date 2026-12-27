"""A real WhatsApp number, through Meta's Cloud API. Off until all four settings are present.

Meta calls our webhook with signed requests. app/phone_chat.py does the rest.
"""

import hashlib
import hmac
import logging
import re
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.llm import MAX_AUDIO
from app.phone_chat import PhoneChat, usable

log = logging.getLogger("resq.whatsapp")

MAX_BODY = 3 * 1024 * 1024  # Meta's limit for one webhook request
MEDIA_HOSTS = (".fbsbx.com", ".facebook.com", ".whatsapp.net")  # the only hosts that may see the token
_PROGRESS = ("SENT", "DELIVERED", "READ")


class WhatsApp(PhoneChat):
    name = "whatsapp"
    window_s = 24 * 3600

    def __init__(self, settings: Settings, *shared, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings, *shared, http=httpx.AsyncClient(
            timeout=15, transport=transport, headers={"Authorization": f"Bearer {settings.whatsapp_token}"}))
        self._base = settings.whatsapp_api_base.rstrip("/")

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
        content = {"kind": "other"}
        if kind == "text":
            content = {"kind": "text", "text": str(message["text"]["body"])}
        elif kind == "audio":
            content = {"kind": "voice", "media": str(message["audio"]["id"])}
        self._keep(str(user or number), str(message["id"]), content, address, float(message["timestamp"]))

    def _delivery(self, status: dict) -> None:
        state = str(status["status"]).upper()
        with self._db.transaction() as tx:
            if state == "FAILED":
                code = str(((status.get("errors") or [{}])[0]).get("code", ""))[:12]
                tx.execute("UPDATE phone_outbox SET state='FAILED', code=? WHERE provider_id=?", (code, status["id"]))
            elif state in _PROGRESS:  # these can arrive out of order
                earlier = _PROGRESS[:_PROGRESS.index(state)]
                tx.execute(f"UPDATE phone_outbox SET state=? WHERE provider_id=? AND state IN ({','.join('?' * len(earlier))})",
                           (state, status["id"], *earlier))

    # The other direction

    async def _recording(self, content):
        media_id = content["media"]
        if not re.fullmatch(r"\w{1,64}", media_id):
            return None, ""
        response = await self._http.get(f"{self._base}/{media_id}", params={"phone_number_id": self._settings.whatsapp_phone_number_id})
        if (about := usable(response, "media")) is None or int(about.get("file_size") or 0) > MAX_AUDIO:
            return None, ""
        url = urlsplit(str(about.get("url")))
        if url.scheme != "https" or not (url.hostname or "").endswith(MEDIA_HOSTS):
            log.error("whatsapp media on an unexpected host")
            return None, ""
        return await self._download(self._http.build_request("GET", url.geturl())), str(about.get("mime_type") or "")

    async def _post(self, address, text):
        return await self._http.post(
            f"{self._base}/{self._settings.whatsapp_phone_number_id}/messages",
            json={"messaging_product": "whatsapp", "recipient_type": "individual", **address,
                  "type": "text", "text": {"preview_url": False, "body": text}})

    def _sent_id(self, body):
        return str(body["messages"][0]["id"])

    def _refusal(self, body):
        return str(body["error"]["code"])


def _list(source: dict, key: str) -> list[dict]:
    items = source.get(key) if isinstance(source, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
