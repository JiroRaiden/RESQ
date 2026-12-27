"""A Telegram bot, so that anyone can chat with RESQ from their own phone. Off without a token.

RESQ asks Telegram for new messages and leaves the question open until one arrives. There is no
webhook to set up and no address to protect. app/phone_chat.py does the rest.

Telegram puts the token in every address, so no address and no exception text may be logged.
"""

import asyncio
import logging
import re

import httpx

from app.config import Settings
from app.llm import MAX_AUDIO
from app.phone_chat import PhoneChat, usable

log = logging.getLogger("resq.telegram")
for _name in ("httpx", "httpcore"):  # they would write the address of each request
    logging.getLogger(_name).setLevel(logging.WARNING)

API = "https://api.telegram.org"
WAIT_S = 25  # how long one question stays open
MAX_PAUSE_S = 60


class Telegram(PhoneChat):
    name = "telegram"

    def __init__(self, settings: Settings, *shared, transport: httpx.AsyncBaseTransport | None = None):
        super().__init__(settings, *shared, http=httpx.AsyncClient(timeout=15, transport=transport))
        self._token = settings.telegram_bot_token.strip()
        self.username: str | None = None  # known after the first contact
        self._next = 0  # the first update not yet stored; asking for it confirms the earlier ones
        self._pause = 1

    @property
    def enabled(self) -> bool:
        return bool(self._token)

    def _call(self, method: str, body: dict, **options):
        return self._http.post(f"{API}/bot{self._token}/{method}", json=body, **options)

    async def listen(self) -> None:
        """Runs until it is cancelled. After an error it waits, longer each time."""
        while True:
            problem = await self._ask()
            if problem is None:
                self._pause = 1
                continue
            log.warning("telegram cannot be reached code=%s", problem)  # 401: wrong token. 409: another copy uses this bot
            await asyncio.sleep(self._pause)
            self._pause = min(self._pause * 2, MAX_PAUSE_S)

    async def _ask(self) -> str | None:
        """One question. Returns an error code or None."""
        try:
            if self.username is None:
                response = await self._call("getMe", {})
                if response.status_code != 200:
                    return str(response.status_code)
                self.username = str(response.json()["result"]["username"])
            response = await self._call("getUpdates", {"offset": self._next, "timeout": WAIT_S, "allowed_updates": ["message"]},
                                        timeout=WAIT_S + 10)
            if response.status_code != 200:
                return str(response.status_code)
            updates = response.json()["result"]
            for update in updates:
                number = int(update["update_id"])
                try:
                    self._store(update["message"], number)
                except (KeyError, TypeError, ValueError, AttributeError) as exc:
                    log.warning("skipped malformed telegram message error=%s", type(exc).__name__)
                self._next = number + 1
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
            return type(exc).__name__
        if updates:
            await self.work()
        return None

    def _store(self, message: dict, number: int) -> None:
        chat = message["chat"]
        if chat["type"] != "private" or message["from"].get("is_bot"):
            return
        content = {"kind": "other"}
        sound = message.get("voice") or message.get("audio")
        if "text" in message:
            content = {"kind": "text", "text": str(message["text"]).removeprefix("/")}  # /start and /stop are commands
        elif sound:
            content = {"kind": "voice", "media": str(sound["file_id"]), "mime": str(sound.get("mime_type") or "audio/ogg"),
                       "size": int(sound.get("file_size") or 0)}
        person = str(int(chat["id"]))
        self._keep(person, f"telegram:{self._cipher.tag(self._token)}:{number}", content, {"chat_id": int(person)}, float(message["date"]))

    # The other direction

    async def _recording(self, content):
        if content["size"] > MAX_AUDIO:
            return None, ""
        about = usable(await self._call("getFile", {"file_id": content["media"]}), "a voice note")
        path = str(((about or {}).get("result") or {}).get("file_path") or "")
        if not re.fullmatch(r"\w[\w/.-]*", path) or ".." in path:
            return None, ""
        return await self._download(self._http.build_request("GET", f"{API}/file/bot{self._token}/{path}")), content["mime"]

    async def _post(self, address, text):
        return await self._call("sendMessage", {**address, "text": text, "link_preview_options": {"is_disabled": True}})

    def _sent_id(self, body):
        return f"telegram:{int(body['result']['message_id'])}"

    def _refusal(self, body):
        return str(body["error_code"])
