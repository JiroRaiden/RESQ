"""Telegram chats, against a stand-in for its Bot API. What all phone chats share is tested in test_whatsapp.py."""

import asyncio
import json
import logging
import re
import time

import httpx
import pytest

from tests.test_console import detail
from tests.test_whatsapp import OGG, Desk

TOKEN = "123456:SECRET-token"
PERSON = 7712345678
ONLY_TELEGRAM = dict(telegram_bot_token=TOKEN, whatsapp_token="")


class BotAPI(httpx.AsyncBaseTransport):
    def __init__(self):
        self.updates, self.sent, self.faults, self.asked, self.down = [], [], [], [], None
        self.path, self.count, self.downloads = "voice/file_1.oga", 0, 0

    async def handle_async_request(self, request):
        assert request.url.host == "api.telegram.org"
        if request.method == "GET":
            self.downloads += 1
            assert request.url.path == f"/file/bot{TOKEN}/{self.path}"
            return httpx.Response(200, content=OGG)
        method, body = request.url.path.removeprefix(f"/bot{TOKEN}/"), json.loads(request.content)
        if self.down:
            self.asked.append(method)
            return httpx.Response(self.down, json={"ok": False, "error_code": self.down})
        if method == "getMe":
            return self.ok({"id": 1, "username": "resq_demo_bot"})
        if method == "getUpdates":
            assert body["timeout"] > 0 and body["allowed_updates"] == ["message"]
            await asyncio.sleep(.01)
            return self.ok([u for u in self.updates if u["update_id"] >= body["offset"]])
        if method == "getFile":
            return self.ok({"file_id": body["file_id"], "file_path": self.path})
        assert method == "sendMessage"
        fault = self.faults.pop(0) if self.faults else None
        if isinstance(fault, Exception):
            raise fault
        if fault:
            return httpx.Response(fault, json={"ok": False, "error_code": fault, "description": "x"})
        self.sent.append(body)
        return self.ok({"message_id": len(self.sent)})

    @staticmethod
    def ok(result):
        return httpx.Response(200, json={"ok": True, "result": result})


class Bot(Desk):
    def __init__(self, path, **overrides):
        super().__init__(path, telegram=BotAPI(), **{**ONLY_TELEGRAM, **overrides})

    def update(self, text=None, *, person=PERSON, kind="private", id=None, **other):
        api = self.telegram
        api.count += 1
        update = {"update_id": id or 1000 + api.count, "message": {
            "message_id": api.count, "date": int(time.time()), "chat": {"id": person, "type": kind},
            "from": {"id": person, "is_bot": False, "first_name": "Zoya"}, **({"text": text} if text is not None else other)}}
        api.updates.append(update)
        return update

    def wait(self, seen=None):
        """Until every update is stored and everything that follows is done."""
        end = time.time() + 5
        while self.services.telegram._next <= max((u["update_id"] for u in self.telegram.updates), default=0):
            assert time.time() < end
            time.sleep(.005)
        self.http.portal.call(self.services.telegram.settle)

    def says(self, *texts, **more):
        for text in texts:
            self.update(text, **more)
            self.wait()
        return self.telegram.sent[-1]["text"] if self.telegram.sent else None

    def speaks(self, heard, clear=True, **voice):
        self.gemini.heard = {"text": heard, "clear": clear}
        self.update(voice={"file_id": "AwAC", "duration": 2, "mime_type": "audio/ogg", "file_size": len(OGG), **voice})
        self.wait()
        return self.telegram.sent[-1]["text"]

    def parcel(self):
        return dict(self.db.one("SELECT c.* FROM conversations c JOIN phone_contacts p ON p.conversation_id=c.id"))


@pytest.fixture
def bot(tmp_path):
    bot = Bot(tmp_path / "t.db")
    yield bot
    bot.close()


def test_a_phone_books_a_delivery_that_the_desk_sees(bot):
    assert "Dellivery" in bot.says("/start") and bot.telegram.sent[0]["chat_id"] == PERSON
    assert "Is this correct" in bot.says("24 December evening")
    awb = bot.parcel()["awb"]
    assert bot.tms.bookings(awb) == 0
    bot.says("yes")
    assert bot.tms.bookings(awb) == 1
    row = bot.http.get("/api/console/queue").json()["rows"][0]
    assert (row["awb"], row["status"], row["channel"]) == (awb, "RESCUED", "telegram")
    assert detail(bot.http, bot.parcel())["messages"][0]["delivery"] == "SENT"


@pytest.mark.parametrize("command,language", [("/start hindi", "hi"), ("start tamil", "ta"), ("/start hinglish", "hinglish"), ("Hi", "en")])
def test_the_start_link_can_choose_a_language(bot, command, language):
    bot.says(command)
    assert bot.parcel()["language"] == language


@pytest.mark.parametrize("stop", ["/stop", "STOP"])
def test_stop_is_final_until_start(bot, stop):
    bot.says("/start", stop)
    count = len(bot.telegram.sent)
    bot.says("hello?")
    assert len(bot.telegram.sent) == count and bot.parcel()["state"] == "OPTED_OUT"
    assert "Dellivery" in bot.says("/start")


@pytest.mark.parametrize("language,heard,yes", [("hindi", "24 दिसंबर शाम को भेज दीजिए", "हाँ"), ("tamil", "24 டிசம்பர் மாலை", "ஆம்")])
def test_a_voice_note_is_read_back_and_needs_a_typed_yes(bot, language, heard, yes):
    bot.says(f"/start {language}")
    assert yes in bot.speaks(heard) and bot.gemini.recordings == [("audio/ogg", OGG)]
    bot.speaks(yes)
    awb = bot.parcel()["awb"]
    assert bot.tms.bookings(awb) == 0
    bot.says(yes)
    assert bot.tms.bookings(awb) == 1


def test_a_hindi_voice_note_written_in_latin_letters_keeps_the_chat_in_hindi(bot):
    bot.says("/start hindi")
    assert re.search("[\u0900-\u097f]", bot.speaks("kal shaam ko bhej dijiye")) and bot.parcel()["language"] == "hi"
    bot.says("kal subah ko bhej dijiye")  # typed that way, it is the customer's choice
    assert bot.parcel()["language"] == "hinglish"


def test_long_recordings_and_odd_file_paths_are_refused(bot):
    bot.says("/start")
    assert "voice note" in bot.speaks("yes", file_size=600_001)
    bot.telegram.path = "voice/../../secret"
    assert "voice note" in bot.speaks("yes")
    assert bot.gemini.recordings == [] and bot.telegram.downloads == 0


def test_groups_bots_and_malformed_updates_are_skipped(bot):
    bot.update("hi", kind="group")
    bot.update("hi")["message"]["from"]["is_bot"] = True
    bot.telegram.updates.append({"update_id": 1500, "message": {"text": "x"}})
    bot.telegram.updates.append({"update_id": 1501})
    bot.update("hi", id=1502)
    bot.wait()
    assert len(bot.telegram.sent) == 1


def test_pictures_get_a_polite_answer(bot):
    bot.says("/start")
    bot.update(photo=[{"file_id": "x"}])
    bot.wait()
    assert "cannot read" in bot.telegram.sent[-1]["text"]


def test_a_restart_repeats_nothing(bot):
    bot.says("/start", "24 December evening", "yes")
    awb = bot.parcel()["awb"]
    bot.close()
    bot.open()  # Telegram hands over every unconfirmed update again
    bot.wait()
    assert len(bot.telegram.sent) == 3 and bot.tms.bookings(awb) == 1


@pytest.mark.parametrize("fault,state,code", [(403, "FAILED", "403"), (400, "FAILED", "400"), (500, "UNKNOWN", "500"),
                                              (httpx.ReadTimeout("x"), "UNKNOWN", "ANSWER_LOST"), (429, "PENDING", "RATE_LIMITED")])
def test_a_message_that_may_have_arrived_is_not_sent_twice(bot, fault, state, code):
    bot.telegram.faults = [fault]
    bot.says("/start")
    assert bot.outbox() == [(state, code)] and bot.telegram.sent == []


def test_a_team_reply_reaches_the_phone(bot):
    bot.says("/start")
    chat = bot.parcel()["id"]
    bot.http.post(f"/api/console/conversations/{chat}/take-over", json={})
    bot.http.post(f"/api/console/conversations/{chat}/reply", json={"text": "Ritu here", "message_id": "m-1234567"})
    bot.wait()
    assert bot.telegram.sent[-1]["text"] == "Ritu here"


def test_one_phone_cannot_use_up_the_service(bot, monkeypatch):
    monkeypatch.setattr("app.phone_chat.MESSAGES_PER_HOUR", 2)
    bot.says("/start", "24 December evening", "yes")
    assert len(bot.telegram.sent) == 2


def test_errors_slow_the_questions_down_and_name_no_secret(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    bot = Bot(tmp_path / "t.db")
    bot.says("/start")
    bot.telegram.down = 401
    time.sleep(1.5)
    assert 1 <= len(bot.telegram.asked) <= 3 and "code=401" in caplog.text
    dump = "\n".join(bot.db.connection.iterdump())
    bot.close()
    assert "SECRET" not in caplog.text + dump and str(PERSON) not in caplog.text + dump


def test_the_desk_shows_the_link_only_after_sign_in(bot):
    bot.says("/start")
    assert bot.http.get("/api/session").json()["telegram"] == "resq_demo_bot"
    bot.http.delete("/api/session")
    assert bot.http.get("/api/session").json()["telegram"] is None


def test_it_is_off_without_a_token_and_works_beside_whatsapp(tmp_path):
    off = Bot(tmp_path / "a.db", telegram_bot_token="")
    off.update("/start")
    time.sleep(.1)
    assert off.telegram.sent == [] and off.http.get("/api/session").json()["telegram"] is None
    off.close()
    both = Bot(tmp_path / "b.db", whatsapp_token="meta-token")
    both.says("/start")
    Desk.says(both, "Hi")
    assert len(both.telegram.sent) == len(both.meta.sent) == 1
    assert {r["channel"] for r in both.http.get("/api/console/queue").json()["rows"]} == {"telegram", "whatsapp"}
    both.close()
