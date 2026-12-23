"""The TMS behaviours found in Phase 2, checked against the fake and the live sandbox.

Live run: RESQ_LIVE_TMS=1 pytest tests/test_tms_contract.py -m live
"""

import asyncio
import os
import re
from datetime import datetime, timedelta

import httpx
import pytest

from app.config import Settings
from app.operations import IST
from app.tms_client import SlidingWindowLimiter
from tests.fake_tms import FakeTMS

NOW = datetime.now(IST).date()
WINDOW = [NOW + timedelta(days=i) for i in range(4)]
OPEN = [d.isoformat() for d in WINDOW if d.weekday() != 6]
ADDRESS = {"line1": "14 Test Block", "landmark": "Bank", "city": "Pune", "pincode": "411021"}
_live = {}


class Api:
    def __init__(self, http, limiter=None):
        self.http, self.limiter = http, limiter

    async def call(self, method, path, body=None, key=None):
        for _ in range(6):
            if self.limiter:
                await self.limiter.acquire()
            r = await self.http.request(method, path, json=body,
                                        headers={"Idempotency-Key": key} if key else {})
            if r.status_code == 429:
                self.limiter.pause(float(r.headers["retry-after"]))
            elif r.status_code != 500:
                return r
        pytest.fail("TMS kept failing")

    async def new(self, reason="CUSTOMER_NOT_REACHABLE"):
        r = await self.call("POST", "/v1/sandbox/ndr", {
            "reason_code": reason, "language": "en", "customer_name": "Test User"})
        return r.json()["awb"]

    async def write(self, awb, action, body, key=None):
        return await self.call("POST", f"/v1/shipments/{awb}/{action}", body, key)

    async def shipment(self, awb):
        return (await self.call("GET", f"/v1/shipments/{awb}")).json()

    async def bookings(self, awb):
        return [e["detail"] for e in (await self.shipment(awb))["timeline"]
                if e["event"] == "REATTEMPT_SCHEDULED"]


@pytest.fixture(params=["fake", pytest.param("live", marks=pytest.mark.live)])
async def api(request):
    if request.param == "fake":
        async with httpx.AsyncClient(transport=FakeTMS(NOW), base_url="http://tms") as http:
            yield Api(http)
        return
    if os.environ.get("RESQ_LIVE_TMS") != "1":
        pytest.skip("set RESQ_LIVE_TMS=1 to call the sandbox")
    async with httpx.AsyncClient(base_url=Settings().tms_base_url, timeout=30) as http:
        if not _live:
            r = await http.post("/v1/sandbox/tenants", json={"name": "contract-test"})
            _live["key"] = r.json()["api_key"]
            _live["limiter"] = SlidingWindowLimiter(25)
        http.headers["Authorization"] = f"Bearer {_live['key']}"
        yield Api(http, _live["limiter"])


def slot(day, name="evening"):
    return {"date": day, "slot": name}


async def test_reused_key_with_new_date_returns_success_but_keeps_old_booking(api):
    awb = await api.new()
    await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-1")
    second = await api.write(awb, "reattempt", slot(OPEN[1], "morning"), f"{awb}-1")
    assert second.status_code == 200
    assert second.headers["idempotent-replay"] == "true"
    assert second.json()["next_attempt"] == slot(OPEN[0])
    assert len(await api.bookings(awb)) == 1


async def test_new_key_records_the_same_booking_twice(api):
    awb = await api.new()
    for n in (1, 2):
        await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-{n}")
    assert len(await api.bookings(awb)) == 2


async def test_changed_date_with_new_key_adds_a_second_booking(api):
    awb = await api.new()
    await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-1")
    await api.write(awb, "reattempt", slot(OPEN[1]), f"{awb}-2")
    assert len(await api.bookings(awb)) == 2


async def test_reattempt_is_accepted_after_a_return(api):
    awb = await api.new()
    assert (await api.write(awb, "rto", {"reason": "x"}, f"{awb}-1")).status_code == 200
    late = await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-2")
    assert late.json()["status"] == "REATTEMPT_SCHEDULED"


async def test_key_is_shared_across_actions(api):
    awb = await api.new()
    await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-1")
    assert (await api.write(awb, "address", ADDRESS, f"{awb}-1")).status_code == 200
    assert (await api.shipment(awb))["address"]["pincode"] != ADDRESS["pincode"]


async def test_new_ndr_is_on_the_last_page_and_closing_shrinks_the_list(api):
    awb = await api.new()
    total = (await api.call("GET", "/v1/ndr?per_page=50")).json()["total"]
    last = (await api.call("GET", f"/v1/ndr?per_page=50&page={-(-total // 50)}")).json()
    assert last["data"][-1]["awb"] == awb and last["next_page"] is None
    await api.write(awb, "rto", {"reason": "x"}, f"{awb}-1")
    assert (await api.call("GET", "/v1/ndr?per_page=50")).json()["total"] == total - 1


async def test_address_and_prepaid_leave_the_ndr_open(api):
    awb = await api.new("ADDRESS_ISSUE")
    await api.write(awb, "address", ADDRESS, f"{awb}-1")
    paid = await api.write(awb, "payment-mode", {"mode": "prepaid"}, f"{awb}-2")
    assert paid.json()["payment_mode"] == "PREPAID_PENDING" and paid.json()["payment_link"]
    row = (await api.call("GET", f"/v1/ndr?awb={awb}")).json()["data"][0]
    assert row["status"] == "open"


async def test_opt_out_blocks_every_later_write(api):
    awb = await api.new()
    await api.write(awb, "opt-out", {}, f"{awb}-1")
    for n, (action, body) in enumerate([("reattempt", slot(OPEN[0])), ("rto", {"reason": "x"})]):
        r = await api.write(awb, action, body, f"{awb}-x{n}")
        assert (r.status_code, r.json()["error"]["code"]) == (409, "OPTED_OUT")


async def test_reattempt_note_is_visible_in_the_timeline(api):
    awb = await api.new()
    await api.write(awb, "reattempt", {**slot(OPEN[0]), "note": "RESQ-abc123"}, f"{awb}-1")
    assert "RESQ-abc123" in (await api.bookings(awb))[0]


async def test_invalid_values_are_rejected_and_do_not_burn_the_key(api):
    awb = await api.new()
    far = (NOW + timedelta(days=9)).isoformat()
    bad = await api.write(awb, "reattempt", slot(far), f"{awb}-1")
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "BAD_DATE")
    pin = await api.write(awb, "address", {**ADDRESS, "pincode": "999999"}, f"{awb}-2")
    assert (pin.status_code, pin.json()["error"]["code"]) == (422, "NOT_SERVICEABLE")
    good = await api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-1")
    assert good.status_code == 200 and "idempotent-replay" not in good.headers


async def test_simultaneous_sends_with_one_key_book_once(api):
    awb = await api.new()
    replies = await asyncio.gather(
        *(api.write(awb, "reattempt", slot(OPEN[0]), f"{awb}-1") for _ in range(3)))
    assert {r.status_code for r in replies} == {200}
    assert len(await api.bookings(awb)) == 1


async def test_pincode_lookup_has_no_cod_information(api):
    body = (await api.call("GET", "/v1/pincodes/400021")).json()
    assert set(body) == {"pincode", "valid", "serviceable"}
    assert re.fullmatch(r"\d{6}", body["pincode"])
