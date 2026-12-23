"""Silence: exactly one reminder, an optional call, then a person."""

import asyncio
import base64
import hashlib
import hmac
from urllib.parse import parse_qs

import httpx
import pytest

from app.config import BrandConfig

WAIT = 121


def sent(rig):
    return [r["masked_text"] for r in rig.db.all("SELECT masked_text FROM messages WHERE sender='agent' ORDER BY rowid")]


async def pass_time(rig, minutes=WAIT):
    rig.minutes += minutes
    return await rig.agent.follow_up()


async def test_one_reminder_then_a_person_and_nothing_more(rig):
    awb, _ = await rig.open()
    assert await pass_time(rig, 119) == 0
    assert await pass_time(rig, 2) == 1
    assert len(sent(rig)) == 2 and "another reminder" in sent(rig)[1]
    assert await rig.agent.follow_up() == 0
    assert await pass_time(rig) == 1
    assert rig.state == "HUMAN_HANDOFF"
    for _ in range(3):
        assert await pass_time(rig, 60) == 0
    assert len(sent(rig)) == 2
    assert rig.events(awb).count("REMINDER_SENT") == 1 and rig.events(awb)[-1] == "NEEDS_HUMAN"


async def test_simultaneous_runs_send_one_reminder(rig):
    await rig.open()
    rig.minutes += WAIT
    await asyncio.gather(*(rig.agent.follow_up() for _ in range(5)))
    assert len(sent(rig)) == 2


async def test_no_second_reminder_after_a_reply_or_a_restart(rig):
    await rig.open()
    await pass_time(rig)
    await rig.say("tomorrow")
    rig.restart()
    before = len(sent(rig))
    assert await pass_time(rig) == 1
    assert len(sent(rig)) == before and rig.state == "HUMAN_HANDOFF"


async def test_a_reply_restarts_the_wait(rig):
    await rig.open()
    rig.minutes += 100
    await rig.say("tomorrow")
    assert await pass_time(rig, 100) == 0
    assert await pass_time(rig, 21) == 1


@pytest.mark.parametrize("texts,state", [
    (["STOP"], "OPTED_OUT"), (["24 December evening", "yes"], "RESCHEDULED"),
    (["cancel the order", "yes"], "RTO_CONFIRMED"), (["you idiot"], "CLOSED"), (["this is fraud"], "HUMAN_HANDOFF")])
async def test_no_reminder_once_there_is_nothing_to_wait_for(rig, texts, state):
    await rig.open()
    await rig.say(*texts)
    assert rig.state == state
    before = len(sent(rig))
    assert await pass_time(rig) == 0 and len(sent(rig)) == before


async def test_no_reminder_while_a_person_owns_the_chat(rig):
    await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert await pass_time(rig) == 0


async def test_stop_about_one_parcel_silences_the_other(rig):
    await rig.open()
    first = rig.conversation
    await rig.open()
    await rig.say("STOP")
    rig.conversation = first
    before = len(sent(rig))
    await pass_time(rig)
    assert rig.state == "OPTED_OUT" and len(sent(rig)) == before


async def test_no_reminder_at_night(rig):
    rig.hour = 20
    await rig.open()
    assert await pass_time(rig) == 0  # 22:01
    assert await pass_time(rig, 11 * 60) == 1  # 09:01 the next day


# Voice

class Phone(httpx.AsyncBaseTransport):
    def __init__(self, answer):
        self.answer, self.requests = answer, []

    async def handle_async_request(self, request):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


TWILIO = {"voice_enabled": True, "voice_provider": "twilio", "voice_from": "+911140001000", "voice_account": "AC1",
          "voice_token": "secret", "public_url": "https://resq.example"}


@pytest.fixture
def voice(rig):
    def use(brand=True, answer=None, **settings):
        rig.settings = rig.settings.model_copy(update=settings)
        rig.voice_transport = Phone(answer)
        rig.start()
        rig.brands._brands["wakefit"] = BrandConfig(name="Wakefit", voice_fallback=brand)
        return rig.voice_transport
    return use


def call(rig):
    return rig.db.one("SELECT * FROM voice_calls")


@pytest.mark.parametrize("enabled,brand", [(False, True), (True, False)])
async def test_voice_needs_both_switches(rig, voice, enabled, brand):
    voice(voice_enabled=enabled, brand=brand)
    await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    assert call(rig) is None and rig.state == "HUMAN_HANDOFF"


async def test_simulated_call_comes_after_the_reminder_and_says_it_is_simulated(rig, voice):
    phone = voice(voice_enabled=True)
    awb, _ = await rig.open()
    await pass_time(rig)
    assert call(rig) is None
    await pass_time(rig)
    assert (call(rig)["status"], call(rig)["simulated"], phone.requests) == ("SIMULATED", 1, [])
    event = rig.db.one("SELECT metadata_masked FROM shipment_events WHERE event_type='VOICE_FALLBACK_TRIGGERED'")
    assert '"simulated": true' in event[0]
    assert rig.state == "AWAITING_RESPONSE"
    await pass_time(rig)
    assert rig.state == "HUMAN_HANDOFF"


async def test_twilio_call(rig, voice):
    phone = voice(answer=httpx.Response(201, json={"sid": "CA9"}), **TWILIO)
    await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    form = parse_qs(phone.requests[0].content.decode())
    assert str(phone.requests[0].url) == "https://api.twilio.com/2010-04-01/Accounts/AC1/Calls.json"
    assert form["To"][0].startswith("+91") and call(rig)["id"] in form["Twiml"][0] and 'language="en-IN"' in form["Twiml"][0]
    assert call(rig)["status"] == "PLACED" and call(rig)["provider_ref"] == "CA9" and not call(rig)["simulated"]


async def test_exotel_call(rig, voice):
    phone = voice(answer=httpx.Response(200, json={"Call": {"Sid": "e1"}}), **TWILIO | {
        "voice_provider": "exotel", "voice_key": "key", "voice_exotel_app": "77"})
    await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    form = parse_qs(phone.requests[0].content.decode())
    assert phone.requests[0].url.path == "/v1/Accounts/AC1/Calls/connect.json"
    assert form["Url"][0].endswith("/AC1/exoml/start_voice/77") and call(rig)["status"] == "PLACED"


@pytest.mark.parametrize("answer,status,state", [
    (httpx.ReadTimeout("lost"), "UNKNOWN", "AWAITING_RESPONSE"), (httpx.Response(503), "UNKNOWN", "AWAITING_RESPONSE"),
    (httpx.Response(401), "FAILED", "HUMAN_HANDOFF"), (httpx.ConnectError("down"), "FAILED", "HUMAN_HANDOFF")])
async def test_a_call_is_never_repeated(rig, voice, answer, status, state):
    phone = voice(answer=answer, **TWILIO)
    awb, _ = await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    assert call(rig)["status"] == status and rig.state == state
    await pass_time(rig)
    assert len(phone.requests) == 1 and rig.state == "HUMAN_HANDOFF"
    assert ("VOICE_FALLBACK_TRIGGERED" in rig.events(awb)) == (status != "FAILED")


async def test_missing_provider_settings_mean_no_call(rig, voice):
    voice(voice_enabled=True, voice_provider="twilio")
    await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    assert call(rig) is None and rig.state == "HUMAN_HANDOFF"


@pytest.mark.parametrize("digit,state", [("1", "HUMAN_HANDOFF"), ("9", "OPTED_OUT")])
async def test_keys_pressed_on_the_call(rig, voice, digit, state):
    voice(voice_enabled=True)
    awb, _ = await rig.open()
    await pass_time(rig)
    await pass_time(rig)
    await rig.agent.call_answered(call(rig)["id"], digit)
    await rig.agent.call_answered(call(rig)["id"], "1")
    assert rig.state == state and rig.events(awb).count("VOICE_ANSWERED") == 1


def test_twilio_signature(rig, voice):
    voice(**TWILIO)
    signed = "https://resq.example/api/voice/twilio/abc" + "CallSidCA9" + "Digits1"
    good = base64.b64encode(hmac.new(b"secret", signed.encode(), hashlib.sha1).digest()).decode()
    assert rig.voice.signature_ok("abc", {"Digits": "1", "CallSid": "CA9"}, good)
    assert not rig.voice.signature_ok("abc", {"Digits": "9", "CallSid": "CA9"}, good)


async def test_no_reminder_when_a_question_follows_a_confirmed_booking(rig):
    await rig.open()
    await rig.say("24 December evening", "yes")
    with rig.db.transaction() as tx:
        tx.execute("UPDATE conversations SET state='COLLECTING_INFORMATION'")
    conv = rig.agent._load(rig.conversation)
    rig.agent._save(conv)
    assert conv.memory.booked and conv.deadline_at is None
    assert await pass_time(rig) == 0
