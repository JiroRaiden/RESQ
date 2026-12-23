import asyncio
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.config import Settings
from app.tms_client import (Priority, SlidingWindowLimiter, TMSAmbiguousWrite, TMSClient,
                            TMSRejected, TMSUnavailable, retry_after_seconds)
from tests.conftest import TODAY
from tests.fake_tms import FakeTMS

AWB = "DLVTEST000000"


class Clock:
    def __init__(self):
        self.now, self.slept = 0.0, []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        await asyncio.sleep(0)  # callers that were just released run before time moves
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


def client_for(transport, clock, limit=25, **options):
    limiter = SlidingWindowLimiter(limit, 60, clock=clock, sleep=clock.sleep)
    return TMSClient("http://tms", "k", limiter, transport=transport, clock=clock,
                     sleep=clock.sleep, **options)


# Rate limiting

async def test_no_sixty_second_window_exceeds_the_limit(clock):
    limiter = SlidingWindowLimiter(25, 60, clock=clock, sleep=clock.sleep)
    sent = []

    async def caller():
        await limiter.acquire()
        sent.append(clock.now)
    await asyncio.gather(*(caller() for _ in range(80)))
    assert len(sent) == 80
    assert max(sum(t <= u < t + 60 for u in sent) for t in sent) == 25


async def test_writes_overtake_queued_polling(clock):
    limiter = SlidingWindowLimiter(1, 60, clock=clock, sleep=clock.sleep)
    await limiter.acquire()
    order = []

    async def caller(priority):
        await limiter.acquire(priority)
        order.append(priority)
    await asyncio.gather(*(caller(p) for p in
                           (Priority.POLL, Priority.POLL, Priority.CUSTOMER, Priority.WRITE)))
    assert order == [Priority.WRITE, Priority.CUSTOMER, Priority.POLL, Priority.POLL]


async def test_cancelled_waiter_does_not_use_a_slot(clock):
    limiter = SlidingWindowLimiter(1, 60, clock=clock, sleep=clock.sleep)
    await limiter.acquire()
    waiting = asyncio.create_task(limiter.acquire())
    await asyncio.sleep(0)
    waiting.cancel()
    await limiter.acquire()
    assert clock.now == pytest.approx(60, abs=0.3)


def test_configured_limit_must_stay_below_the_tms_limit():
    assert Settings(_env_file=None).tms_rate_limit == 25
    with pytest.raises(ValueError):
        Settings(_env_file=None, tms_rate_limit=30)


async def test_retries_are_counted_by_the_limiter(clock):
    tms = FakeTMS(TODAY)
    tms.read_faults.extend(["500"] * 3)
    client = client_for(tms, clock, limit=2, backoff_base=0)
    await client.get_shipment(AWB)
    assert len(tms.calls) == 4 and clock.now >= 60


# Retries

@pytest.mark.parametrize("fault", ["500", "502", "503", "504", "429", "timeout"])
async def test_reads_retry_transient_failures(clock, fault):
    tms = FakeTMS(TODAY)
    tms.read_faults.extend([fault, fault])
    assert (await client_for(tms, clock).get_shipment(AWB))["awb"] == AWB
    assert len(tms.calls) == 3


async def test_reads_give_up_after_the_limit(clock):
    tms = FakeTMS(TODAY)
    tms.read_faults.extend(["503"] * 9)
    with pytest.raises(TMSUnavailable):
        await client_for(tms, clock, max_attempts=4).get_shipment(AWB)
    assert len(tms.calls) == 4


async def test_not_found_is_not_retried(clock):
    tms = FakeTMS(TODAY)
    with pytest.raises(TMSRejected) as error:
        await client_for(tms, clock).get_shipment("NOPE")
    assert error.value.status == 404 and len(tms.calls) == 1


def test_backoff_grows_with_jitter_and_a_cap(clock):
    client = client_for(FakeTMS(TODAY), clock, backoff_base=1, backoff_cap=8)
    for attempt, ceiling in ((1, 1), (2, 2), (3, 4), (4, 8), (9, 8)):
        values = {client._backoff(attempt) for _ in range(50)}
        assert all(ceiling / 2 <= v <= ceiling for v in values) and len(values) > 1


async def test_429_waits_for_retry_after_then_sends_the_write(clock):
    tms = FakeTMS(TODAY)
    tms.write_faults.append("429")
    await client_for(tms, clock).write(AWB, "opt-out", {}, "k1")
    assert clock.now >= 7 and tms.count(AWB, "CUSTOMER_OPTED_OUT") == 1


@pytest.mark.parametrize("value,expected", [("40", 40), ("-1", 0), ("soon", None), (None, None)])
def test_retry_after_numbers(value, expected):
    assert retry_after_seconds(value) == expected


def test_retry_after_http_date():
    when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    assert 27 <= retry_after_seconds(when) <= 30


@pytest.mark.parametrize("fault", ["timeout_before", "timeout_after", "500_before", "500_after"])
async def test_unclear_writes_are_never_repeated_by_the_client(clock, fault):
    tms = FakeTMS(TODAY)
    tms.write_faults.append(fault)
    with pytest.raises(TMSAmbiguousWrite):
        await client_for(tms, clock).write(AWB, "rto", {"reason": "x"}, "k1")
    assert tms.writes() == 1


# Cache

async def test_reads_are_cached_until_a_write(clock):
    tms = FakeTMS(TODAY)
    client = client_for(tms, clock)
    await client.get_shipment(AWB)
    await client.get_shipment(AWB)
    assert len(tms.calls) == 1
    await client.write(AWB, "rto", {"reason": "x"}, "k1")
    assert (await client.get_shipment(AWB))["status"] == "RTO_CONFIRMED"
    clock.now += 21
    await client.get_shipment(AWB)
    assert len(tms.calls) == 4


async def test_read_that_overlaps_a_write_does_not_refill_the_cache(clock):
    tms = FakeTMS(TODAY)
    client = client_for(tms, clock)
    release = asyncio.Event()
    original = client._get

    async def slow(*args, **kwargs):
        body = dict(await original(*args, **kwargs))
        await release.wait()
        return body
    client._get = slow
    reading = asyncio.create_task(client.get_shipment(AWB))
    await asyncio.sleep(0.01)
    await client.write(AWB, "rto", {"reason": "x"}, "k1")
    release.set()
    await reading
    assert (await client.get_shipment(AWB))["status"] == "RTO_CONFIRMED"


# Pagination

async def test_pagination_reads_every_row_within_the_limit(clock):
    tms = FakeTMS(TODAY, ndr_count=120)
    client = client_for(tms, clock, limit=2)
    rows = [row["awb"] async for row in client.iter_ndrs()]
    assert len(rows) == len(set(rows)) == 120
    assert len(tms.calls) == 3 and clock.now >= 60


async def test_pagination_of_an_empty_list(clock):
    assert [r async for r in client_for(FakeTMS(TODAY, 0), clock).iter_ndrs()] == []


async def test_pagination_retries_a_failed_page(clock):
    tms = FakeTMS(TODAY, ndr_count=60)
    tms.read_faults.extend(["ok", "500"])
    assert len([r async for r in client_for(tms, clock).iter_ndrs()]) == 60


async def test_failed_page_is_an_error_not_the_end(clock):
    tms = FakeTMS(TODAY, ndr_count=60)
    tms.read_faults.extend(["ok"] + ["500"] * 5)
    with pytest.raises(TMSUnavailable):
        [r async for r in client_for(tms, clock).iter_ndrs()]


@pytest.mark.parametrize("extra,ok", [({}, True), ({"next_page": 1}, False),
                                      ({"next_page": "2"}, False)])
async def test_missing_or_looping_next_page(clock, extra, ok):
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"data": [{"awb": "A"}], **extra}))
    rows = client_for(transport, clock).iter_ndrs()
    if ok:
        assert len([r async for r in rows]) == 1
    else:
        with pytest.raises(TMSUnavailable):
            [r async for r in rows]


@pytest.mark.parametrize("awb", ["../ndr", "a/b", "", "x?y=1"])
async def test_identifiers_cannot_change_the_route(clock, awb):
    tms = FakeTMS(TODAY)
    with pytest.raises(TMSRejected):
        await client_for(tms, clock).get_shipment(awb)
    assert tms.calls == []
