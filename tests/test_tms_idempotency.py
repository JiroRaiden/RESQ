"""One customer decision must never become two bookings."""

import asyncio
import hashlib
import json

import pytest

from app.operations import Action, Outcome, State, fingerprint
from tests.conftest import Rig, TODAY
from tests.fake_tms import FakeTMS

AWB = "DLVTEST000000"
EVENING = {"date": "2026-12-24", "slot": "evening"}
MORNING = {"date": "2026-12-25", "slot": "morning"}
ADDRESS = {"line1": "Flat 302, Shanti Apartments", "landmark": "SBI ATM", "city": "Mumbai",
           "pincode": "400021"}


async def test_successful_booking_is_sent_once_and_confirmed(rig, tms):
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert result.confirmed and result.state is State.SUCCEEDED
    assert tms.bookings(AWB) == tms.writes() == 1
    assert rig.events(AWB) == ["TMS_WRITE_ATTEMPT", "TMS_WRITE_CONFIRMED"]


# The critical scenario, with and without the TMS honouring the key.

@pytest.mark.parametrize("fault", ["timeout_after", "500_after", "garbage_after"])
@pytest.mark.parametrize("honour_keys", [True, False])
async def test_lost_response_gives_exactly_one_booking(tmp_path, fault, honour_keys):
    tms = FakeTMS(TODAY, honour_keys=honour_keys)
    tms.write_faults.append(fault)
    rig = Rig(tmp_path / "a.db", tms)
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert result.confirmed and result.state is State.RECONCILED
    assert tms.bookings(AWB) == 1
    assert tms.writes() == 1, "the write must not be sent again"
    assert rig.events(AWB) == ["TMS_WRITE_ATTEMPT", "TMS_WRITE_UNKNOWN", "TMS_WRITE_RECONCILED",
                               "TMS_WRITE_CONFIRMED"]


async def test_one_stale_read_does_not_cause_a_resend(tmp_path):
    tms = FakeTMS(TODAY, honour_keys=False)
    tms.write_faults.append("timeout_after")
    tms.stale_reads = 2
    rig = Rig(tmp_path / "a.db", tms)
    assert (await rig.run(AWB, Action.REATTEMPT, EVENING)).confirmed
    assert tms.writes() == tms.bookings(AWB) == 1


async def test_write_that_never_arrived_is_resent_with_the_same_key(rig, tms):
    tms.write_faults.extend(["timeout_before", "timeout_after"])
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert result.confirmed and tms.bookings(AWB) == 1 and tms.writes() == 2
    op, = rig.operations(AWB)
    assert set(tms.keys) == {op["idempotency_key"]} and op["sends"] == 2


async def test_long_staleness_is_covered_by_the_repeated_key(rig, tms):
    tms.write_faults.append("timeout_after")
    tms.stale_reads = 3  # every reconciliation read is stale
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert result.confirmed and result.state is State.RECONCILED
    assert tms.bookings(AWB) == 1 and len(tms.keys) == 2


async def test_unreadable_tms_escalates_without_a_resend(rig, tms):
    tms.write_faults.append("timeout_after")
    tms.read_faults.extend(["ok"] + ["500"] * 15)
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert result.outcome is Outcome.UNCLEAR and not result.confirmed
    assert result.state is State.ESCALATED and tms.writes() == 1


async def test_resends_are_bounded(rig, tms):
    tms.write_faults.extend(["500_before"] * 10)
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert (result.state, result.code) == (State.ESCALATED, "RESEND_LIMIT")
    assert tms.writes() == 3 and tms.bookings(AWB) == 0


# Changed dates

async def test_changed_date_has_its_own_fingerprint_and_key(rig, tms):
    for awb, payload in ((AWB, EVENING), ("DLVTEST000001", MORNING)):
        assert (await rig.run(awb, Action.REATTEMPT, payload)).confirmed
    a, b = rig.operations(AWB) + rig.operations("DLVTEST000001")
    assert a["idempotency_key"] != b["idempotency_key"]
    assert fingerprint(AWB, Action.REATTEMPT, EVENING) != fingerprint(
        AWB, Action.REATTEMPT, MORNING)


def test_fingerprint_follows_the_specified_formula():
    text = AWB + "reattempt" + json.dumps(EVENING, sort_keys=True, separators=(",", ":"))
    assert fingerprint(AWB, Action.REATTEMPT, dict(reversed(EVENING.items()))) \
        == hashlib.sha256(text.encode()).hexdigest()


async def test_changed_date_is_blocked_while_the_first_is_unresolved(rig, tms):
    tms.write_faults.append("500_before")
    tms.read_faults.extend(["ok"] + ["500"] * 15)
    assert (await rig.run(AWB, Action.REATTEMPT, EVENING)).state is State.ESCALATED
    second = await rig.run(AWB, Action.REATTEMPT, MORNING)
    assert (second.outcome, second.code) == (Outcome.BLOCKED, "EARLIER_WRITE_UNRESOLVED")
    assert tms.writes() == 1 and tms.bookings(AWB) == 0
    assert rig.events(AWB)[-1] == "TMS_WRITE_BLOCKED"


async def test_later_read_settles_an_escalation_and_keeps_one_booking(rig, tms):
    tms.write_faults.append("timeout_after")
    tms.read_faults.extend(["ok"] + ["500"] * 15)
    assert (await rig.run(AWB, Action.REATTEMPT, EVENING)).state is State.ESCALATED
    second = await rig.run(AWB, Action.REATTEMPT, MORNING)
    assert (second.outcome, second.code) == (Outcome.REFUSED, "ALREADY_BOOKED")
    assert rig.operations(AWB)[0]["state"] == State.RECONCILED and tms.bookings(AWB) == 1


async def test_second_date_after_a_confirmed_booking_needs_a_person(rig, tms):
    await rig.run(AWB, Action.REATTEMPT, EVENING)
    second = await rig.run(AWB, Action.REATTEMPT, MORNING)
    assert (second.outcome, second.code) == (Outcome.REFUSED, "ALREADY_BOOKED")
    assert tms.bookings(AWB) == 1


async def test_returning_to_an_earlier_choice_is_not_silently_replayed(tmp_path, tms):
    """With rebooking on: evening, morning, evening must end on evening."""
    rig = Rig(tmp_path / "a.db", tms, allow_rebooking=True)
    for choice in (EVENING, MORNING, EVENING):
        assert (await rig.run(AWB, Action.REATTEMPT, choice)).confirmed
        assert tms.shipments[AWB]["next_attempt"] == choice
    assert [op["sequence"] for op in rig.operations(AWB)] == [0, 0, 1]


async def test_success_reply_holding_another_booking_is_not_trusted(rig, tms):
    """Reproduces the sandbox: HTTP 200 whose body is an older result."""
    other = {**tms.shipments[AWB], "status": "REATTEMPT_SCHEDULED", "next_attempt": MORNING}

    class AnyKey(dict):
        def __contains__(self, _): return True
        def __getitem__(self, _): return other
    tms.replies = AnyKey()
    result = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert not result.confirmed and result.state is State.ESCALATED


# Repeats, concurrency, restarts

async def test_repeating_a_confirmed_request_sends_nothing(rig, tms):
    await rig.run(AWB, Action.REATTEMPT, EVENING)
    again = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert again.confirmed and tms.writes() == 1


async def test_twenty_simultaneous_requests_book_once(rig, tms):
    tms.latency = 0.001
    results = await asyncio.gather(*(
        rig.run(AWB, Action.REATTEMPT, EVENING if i % 2 else MORNING) for i in range(20)))
    assert tms.bookings(AWB) == tms.writes() == 1
    assert sum(r.confirmed for r in results) == 10


async def test_two_processes_on_one_database_book_once(tmp_path, tms):
    first = Rig(tmp_path / "a.db", tms)
    second = Rig(tmp_path / "a.db", tms)
    second.settings = first.settings
    second.start()
    second.tenant = first.tenant
    tms.latency = 0.002
    results = await asyncio.gather(first.run(AWB, Action.REATTEMPT, EVENING),
                                   second.run(AWB, Action.REATTEMPT, MORNING))
    assert tms.bookings(AWB) == 1
    assert sorted(r.outcome for r in results) == [Outcome.BLOCKED, Outcome.CONFIRMED]


@pytest.mark.parametrize("arrived", [True, False])
async def test_crash_during_a_write_is_recovered_with_one_booking(rig, tms, arrived):
    class Crash(BaseException):
        pass

    def crash(*_args, **_kwargs):
        raise Crash
    if not arrived:
        tms.write_faults.append("500_before")
    rig.ops._finish = rig.ops._mark_unknown = crash
    with pytest.raises(Crash):
        await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert rig.operations(AWB)[0]["state"] == State.IN_PROGRESS
    rig.restart()
    result, = await rig.ops.recover()
    assert result.confirmed and tms.bookings(AWB) == 1
    assert await rig.ops.recover() == []


async def test_recovery_does_not_book_a_date_that_has_passed(rig, tms):
    tms.write_faults.append("500_before")
    rig.ops._reconcile = None  # stops the process after the unclear send
    with pytest.raises(TypeError):
        await rig.run(AWB, Action.REATTEMPT, EVENING)
    rig.restart()
    rig.today = tms.today = TODAY.replace(day=26)
    result, = await rig.ops.recover()
    assert (result.state, result.code) == (State.ESCALATED, "DATE_OUT_OF_WINDOW")
    assert tms.bookings(AWB) == 0


async def test_caller_disconnect_does_not_interrupt_the_write(rig, tms):
    tms.latency = 0.01
    task = asyncio.create_task(rig.run(AWB, Action.REATTEMPT, EVENING))
    await asyncio.sleep(0.015)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await rig.ops.drain()
    assert rig.operations(AWB)[0]["state"] == State.SUCCEEDED and tms.bookings(AWB) == 1


# Checks the TMS does not make

async def test_no_reattempt_after_a_return(rig, tms):
    assert (await rig.run(AWB, Action.RTO)).confirmed
    late = await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert (late.outcome, late.code) == (Outcome.REFUSED, "ALREADY_RETURNED")
    assert tms.bookings(AWB) == 0


@pytest.mark.parametrize("action,payload,code", [
    (Action.REATTEMPT, {"date": "2026-12-27", "slot": "evening"}, "DATE_OUT_OF_WINDOW"),
    (Action.REATTEMPT, {"date": "2026-12-22", "slot": "evening"}, "DATE_OUT_OF_WINDOW"),
    (Action.REATTEMPT, {"date": "2026-12-24", "slot": "night"}, "INVALID_PAYLOAD"),
    (Action.REATTEMPT, {**EVENING, "discount": 10}, "INVALID_PAYLOAD"),
    (Action.ADDRESS, {**ADDRESS, "pincode": "40002"}, "INVALID_PAYLOAD"),
])
async def test_invalid_requests_never_reach_the_tms(rig, tms, action, payload, code):
    result = await rig.run(AWB, action, payload)
    assert (result.outcome, result.code) == (Outcome.REFUSED, code) and tms.calls == []


async def test_sunday_is_refused_inside_the_window(rig, tms):
    rig.today = TODAY.replace(day=26)
    result = await rig.run(AWB, Action.REATTEMPT, {"date": "2026-12-27", "slot": "evening"})
    assert result.code == "DATE_IS_SUNDAY"


async def test_tms_rejection_is_final_and_allows_a_correction(rig, tms):
    bad = await rig.run(AWB, Action.ADDRESS, {**ADDRESS, "pincode": "999999"})
    assert (bad.outcome, bad.code) == (Outcome.REFUSED, "NOT_SERVICEABLE")
    assert (await rig.run(AWB, Action.ADDRESS, ADDRESS)).confirmed


@pytest.mark.parametrize("action,payload,event", [
    (Action.ADDRESS, ADDRESS, "ADDRESS_UPDATED"), (Action.PREPAID, None, "PAYMENT_LINK_SENT"),
    (Action.RTO, None, "RTO_CONFIRMED"), (Action.OPT_OUT, None, "CUSTOMER_OPTED_OUT")])
async def test_every_action_survives_a_lost_response(rig, tms, action, payload, event):
    tms.write_faults.append("timeout_after")
    assert (await rig.run(AWB, action, payload)).confirmed and tms.count(AWB, event) == 1


# Opt-out

async def test_stop_goes_through_while_a_booking_is_unclear(rig, tms):
    tms.write_faults.append("500_before")
    tms.read_faults.extend(["ok"] + ["500"] * 15)
    await rig.run(AWB, Action.REATTEMPT, EVENING)
    assert (await rig.run(AWB, Action.OPT_OUT)).confirmed
    assert tms.shipments[AWB]["opted_out"]


async def test_stop_is_retried_later_when_the_tms_is_down(rig, tms):
    tms.write_faults.extend(["connect_error"] * 5)
    assert not (await rig.run(AWB, Action.OPT_OUT)).confirmed
    rig.restart()
    result, = await rig.ops.recover()
    assert result.confirmed and tms.shipments[AWB]["opted_out"]


# Operator resolution

async def test_operator_cannot_settle_against_the_tms(rig, tms):
    tms.write_faults.extend(["500_before"] * 3)
    op = await rig.run(AWB, Action.REATTEMPT, EVENING)
    wrong = await rig.ops.resolve(op.operation_id, applied=True, actor="operator:1")
    assert (wrong.outcome, wrong.code) == (Outcome.UNCLEAR, "TMS_DISAGREES")
    right = await rig.ops.resolve(op.operation_id, applied=False, actor="operator:1")
    assert right.state is State.FAILED
    assert (await rig.run(AWB, Action.REATTEMPT, MORNING)).confirmed and tms.bookings(AWB) == 1
