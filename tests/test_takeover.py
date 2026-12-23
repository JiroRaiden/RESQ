"""One person or the agent writes to the customer, never both."""

import asyncio

import pytest

from app.agent import Conflict
from app.operations import Action

BOOKING = {"date": "2026-12-24", "slot": "evening"}


async def refused(work, code):
    with pytest.raises(Conflict) as error:
        await work
    assert error.value.code == code


async def test_takeover_silences_the_agent_and_resume_restores_it(rig, tms):
    awb, _ = await rig.open()
    await rig.say("24 December evening")
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert await rig.say("yes") is None and tms.writes() == 0
    await rig.agent.reply_as(rig.conversation, "Ritu", "I will check this for you", message_id="abcdefgh-1")
    await rig.agent.resume(rig.conversation, "Ritu")
    # The old plan is gone: a late yes must not book it.
    await rig.say("yes")
    assert tms.writes() == 0
    await rig.say("24 December evening", "yes")
    assert rig.state == "RESCHEDULED" and tms.writes() == 1
    row = rig.db.one("SELECT actor FROM shipment_events WHERE event_type='HUMAN_TAKEOVER'")
    assert row["actor"] == "Ritu" and "AUTOMATION_RESUMED" in rig.events(awb)


async def test_only_the_owner_may_act(rig, tms):
    await rig.open()
    c, agent = rig.conversation, rig.agent
    for work in (agent.reply_as(c, "Asha", "hi", message_id="abcdefgh"), agent.resume(c, "Asha"), agent.close(c, "Asha"),
                 agent.act_as(c, "Asha", Action.REATTEMPT, BOOKING)):
        await refused(work, "NOT_THE_OWNER")
    await agent.take_over(c, "Ritu")
    await refused(agent.take_over(c, "Asha"), "OWNED_BY_ANOTHER_PERSON")
    await agent.take_over(c, "Asha", replace_owner=True)
    await refused(agent.reply_as(c, "Ritu", "hi", message_id="abcdefgh"), "NOT_THE_OWNER")
    assert tms.writes() == 0


async def test_simultaneous_takeovers_have_one_winner(rig):
    await rig.open()
    results = await asyncio.gather(*(rig.agent.take_over(rig.conversation, n) for n in ("A", "B", "C")), return_exceptions=True)
    assert sum(r is None for r in results) == 1


async def test_takeover_waits_for_the_write_in_progress(rig, tms):
    awb, _ = await rig.open()
    await rig.say("24 December evening")
    receiving = asyncio.create_task(rig.say("yes"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert receiving.done() or await receiving
    senders = [r["sender"] for r in rig.db.all("SELECT sender FROM messages ORDER BY rowid")]
    assert senders[-1] == "agent" and tms.writes() == 1
    events = rig.events(awb)
    assert events.index("TMS_WRITE_CONFIRMED") < events.index("HUMAN_TAKEOVER")


async def test_stop_ends_the_takeover(rig):
    await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert await rig.say("STOP")
    await refused(rig.agent.reply_as(rig.conversation, "Ritu", "sorry", message_id="abcdefgh"), "NOT_THE_OWNER")
    await refused(rig.agent.take_over(rig.conversation, "Ritu"), "OPTED_OUT")


async def test_double_click_sends_one_masked_reply(rig):
    await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    for _ in range(2):
        await rig.agent.reply_as(rig.conversation, "Ritu", "Call me on 9876543210", message_id="abcdefgh")
    rows = rig.db.all("SELECT masked_text FROM messages WHERE sender='human'")
    assert [r[0] for r in rows] == ["Call me on [PHONE]"]


async def test_operator_booking_uses_the_same_protection(rig, tms):
    awb, _ = await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    for _ in range(2):
        assert (await rig.agent.act_as(rig.conversation, "Ritu", Action.REATTEMPT, BOOKING)).confirmed
    assert tms.writes() == 1
    changed = await rig.agent.act_as(rig.conversation, "Ritu", Action.REATTEMPT, BOOKING | {"slot": "morning"})
    assert not changed.confirmed and tms.writes() == 1
    await rig.agent.resume(rig.conversation, "Ritu")
    assert rig.state == "RESCHEDULED"


async def test_operator_cannot_pass_brand_rules(rig, tms):
    await rig.open(brand="Unknown Brand")
    await rig.agent.take_over(rig.conversation, "Ritu")
    await refused(rig.agent.act_as(rig.conversation, "Ritu", Action.RTO, {}), "BRAND_NOT_ALLOWED")
    assert tms.writes() == 0


async def test_no_resume_while_a_write_is_unresolved(rig, tms):
    awb, _ = await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert (await rig.agent.act_as(rig.conversation, "Ritu", Action.REATTEMPT, BOOKING)).confirmed
    with rig.db.transaction() as tx:
        tx.execute("UPDATE tms_operations SET state='ESCALATED'")
    await refused(rig.agent.resume(rig.conversation, "Ritu"), "WRITE_UNRESOLVED")


async def test_close_after_a_return(rig):
    await rig.open()
    await rig.agent.take_over(rig.conversation, "Ritu")
    assert (await rig.agent.act_as(rig.conversation, "Ritu", Action.RTO, {})).confirmed
    await rig.agent.close(rig.conversation, "Ritu")
    assert rig.state == "RTO_CONFIRMED"
