import asyncio

import pytest

from app.agent import TRANSITIONS, ConvState as S, InvalidTransition
from tests.conftest import TODAY


def test_every_state_has_rules_and_opt_out_is_final():
    assert set(TRANSITIONS) == set(S) and TRANSITIONS[S.OPTED_OUT] == set()
    assert all(S.OPTED_OUT in targets for state, targets in TRANSITIONS.items()
               if state not in (S.OPTED_OUT, S.CONTACTED))


async def test_invalid_transitions_are_rejected(rig):
    await rig.open()
    conv = rig.agent._load(rig.conversation)
    with pytest.raises(InvalidTransition):
        conv.move(S.RESCHEDULED)


async def test_nothing_is_written_before_a_yes(rig, tms):
    awb, _ = await rig.open()
    for text in ("tomorrow evening", "hmm", "yes but make it morning"):
        await rig.say(text)
    assert tms.writes() == 0
    assert "Done" in await rig.say("yes")
    assert tms.shipments[awb]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}
    assert rig.state == S.RESCHEDULED


async def test_no_changes_the_plan_without_a_write(rig, tms):
    awb, _ = await rig.open()
    await rig.say("tomorrow evening", "no", "friday morning", "yes")
    assert tms.shipments[awb]["next_attempt"] == {"date": "2026-12-25", "slot": "morning"} and tms.writes() == 1


async def test_success_is_not_claimed_when_the_tms_is_unclear(rig, tms):
    await rig.open()
    await rig.say("tomorrow evening")
    tms.write_faults.extend(["500_before"] * 5)
    reply = await rig.say("yes")
    assert "Done" not in reply and "could not confirm" in reply and rig.state == S.HUMAN


async def test_lost_response_ends_in_one_booking_and_a_true_confirmation(rig, tms):
    awb, _ = await rig.open()
    tms.write_faults.append("timeout_after")
    assert "booked for Thursday" in await rig.say("tomorrow evening", "yes")
    assert tms.bookings(awb) == tms.writes() == 1
    assert "TMS_WRITE_RECONCILED" in rig.events(awb)


async def test_state_survives_a_restart(rig, tms):
    awb, _ = await rig.open()
    await rig.say("tomorrow evening")
    rig.restart()
    await rig.say("yes")
    assert tms.bookings(awb) == 1


async def test_crash_after_the_yes_is_completed_once(rig, tms):
    awb, _ = await rig.open()
    await rig.say("tomorrow evening")

    async def crash(*_a, **_k):
        await execute(*_a, **_k)
        raise SystemError
    execute, rig.ops.execute = rig.ops.execute, crash
    with pytest.raises(SystemError):
        await rig.say("yes")
    assert rig.state == S.ACTION_PENDING
    rig.restart()
    assert "booked for Thursday" in await rig.say("hello?")
    assert tms.bookings(awb) == 1 and rig.state == S.RESCHEDULED


async def test_simultaneous_copies_of_a_yes_book_once_and_get_one_answer(rig, tms):
    awb, _ = await rig.open()
    await rig.say("tomorrow evening")
    tms.latency = 0.005
    answers = await asyncio.gather(*(rig.agent.receive(rig.conversation, "yes") for _ in range(5)))
    assert tms.bookings(awb) == 1 and len({a[0] for a in answers}) == 1


async def test_second_yes_after_a_reply_answers_the_new_question(rig, tms):
    awb, _ = await rig.open("COD_NOT_READY")
    await rig.say("yes", "yes")
    assert tms.shipments[awb]["payment_mode"] == "PREPAID_PENDING"


async def test_message_ids_make_retries_safe(rig):
    await rig.open()
    first = await rig.agent.receive(rig.conversation, "tomorrow", message_id="m1")
    assert await rig.agent.receive(rig.conversation, "tomorrow", message_id="m1") == first
    assert rig.db.one("SELECT COUNT(*) FROM messages WHERE sender='customer'")[0] == 1


async def test_different_messages_at_once_are_handled_in_turn(rig):
    await rig.open()
    await asyncio.gather(*(rig.agent.receive(rig.conversation, t) for t in ("friday", "morning")))
    assert rig.state == S.CONFIRMING


async def test_three_unclear_answers_go_to_a_person(rig, tms):
    awb, _ = await rig.open()
    await rig.say("asdf", "qwer", "zxcv")
    assert rig.state == S.HUMAN and "NEEDS_HUMAN" in rig.events(awb) and tms.writes() == 0


async def test_sunday_past_and_far_dates_are_explained(rig, tms):
    await rig.open()
    assert "Sunday" in await rig.say("Sunday morning")
    rig.hour = 17
    assert "already passed" in await rig.say("today morning")


async def test_changing_a_confirmed_booking_goes_to_a_person(rig, tms):
    awb, _ = await rig.open()
    await rig.say("tomorrow evening", "yes")
    assert "already booked" in await rig.say("make it friday morning")
    assert tms.bookings(awb) == 1 and rig.state == S.HUMAN


async def test_starting_twice_sends_one_opening(rig, tms):
    awb, opening = await rig.open()
    again = await rig.agent.start(rig.tenant, awb)
    assert again == (rig.conversation, [opening]) and rig.events(awb).count("OUTREACH_SENT") == 1


async def test_timeline_of_a_complete_rescue(rig):
    awb, _ = await rig.open("ADDRESS_ISSUE")
    await rig.say("Flat 9, Hill Road, near SBI, 400021", "yes", "tomorrow evening", "yes")
    write = ["OUTCOME_CAPTURED", "TMS_WRITE_ATTEMPT", "TMS_WRITE_CONFIRMED"]
    assert rig.events(awb) == ["NDR_INGESTED", "OUTREACH_SENT", "PII_MASKED", "PINCODE_CHECKED", *write, *write]


@pytest.mark.parametrize("reason", ["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED",
                                    "CUSTOMER_REFUSED", "COD_NOT_READY", "SOMETHING_NEW"])
@pytest.mark.parametrize("language", ["en", "hi", "ta", None, "xx"])
async def test_openings(rig, reason, language):
    _, text = await rig.open(reason, language)
    assert "STOP" in text and "Wakefit" in text and "{" not in text


async def test_agent_is_silent_while_a_person_owns_the_chat_but_stop_still_works(rig, tms):
    await rig.open()
    with rig.db.transaction() as tx:
        tx.execute("UPDATE conversations SET owner='ritu' WHERE id=?", (rig.conversation,))
    assert await rig.say("24 December evening", "yes") is None
    assert tms.writes() == 0
    stored = rig.db.one("SELECT count(*) n FROM messages WHERE conversation_id=? AND sender='customer'", (rig.conversation,))
    assert stored["n"] == 2
    assert await rig.say("STOP")
    assert rig.state == "OPTED_OUT"
