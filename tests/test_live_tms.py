"""RESQ core against the real sandbox. Run: RESQ_LIVE_TMS=1 pytest -m live

The sandbox did not lose a response in our probes, so the loss is caused on our side:
the real TMS receives and processes the write, then the reply is thrown away.
"""

import os
from datetime import datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet

from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.ingest import Ingestor
from app.operations import IST, Action, OperationService, Outcome, State
from app.tenants import TMSGateway

pytestmark = [pytest.mark.live, pytest.mark.skipif(
    os.environ.get("RESQ_LIVE_TMS") != "1", reason="set RESQ_LIVE_TMS=1 to call the sandbox")]


class DropsReplies(httpx.AsyncBaseTransport):
    def __init__(self):
        self.real = httpx.AsyncClient(timeout=30)
        self.drop = 0
        self.posts = 0

    async def handle_async_request(self, request):
        reply = await self.real.request(request.method, request.url, content=await request.aread(),
                                        headers={k: v for k, v in request.headers.items()
                                                 if k in ("authorization", "content-type",
                                                          "idempotency-key")})
        if request.method == "POST" and "/shipments/" in request.url.path:
            self.posts += 1
            if self.drop:
                self.drop -= 1
                raise httpx.ReadTimeout("reply dropped by the test", request=request)
        return httpx.Response(reply.status_code, content=reply.content, headers={
            k: v for k, v in reply.headers.items()
            if k in ("retry-after", "idempotent-replay", "content-type")})


@pytest.fixture
async def live(tmp_path):
    settings = Settings(_env_file=None, db_path=str(tmp_path / "live.db"),
                        secret_key=Fernet.generate_key().decode())
    wire = DropsReplies()
    reply = await wire.real.post(settings.tms_base_url + "/v1/sandbox/tenants",
                                 json={"name": "resq-live-test"})
    db, cipher = Database(settings.db_path), Cipher(settings.secret_key)
    gateway = TMSGateway(db, cipher, settings, transport=wire)

    class Live:
        tenant = gateway.register(reply.json()["api_key"])
        client = gateway.client(tenant)
        ops = OperationService(db, cipher, gateway, settings)
        ingestor = Ingestor(db, cipher, gateway)
        transport, database = wire, db
    yield Live
    await gateway.aclose()
    await wire.real.aclose()
    db.close()


async def test_lost_replies_on_the_real_tms_give_one_booking(live):
    today = datetime.now(IST).date()
    days = [d.isoformat() for i in range(4)
            if (d := today + timedelta(days=i)).weekday() != 6]
    awb = (await live.client.create_sandbox_ndr("CUSTOMER_NOT_REACHABLE", "en", "Test User"))["awb"]
    live.transport.drop = 1
    choice = {"date": days[1], "slot": "evening"}
    result = await live.ops.execute(live.tenant, awb, Action.REATTEMPT, choice)
    assert result.confirmed and result.state is State.RECONCILED
    assert live.transport.posts == 1

    changed = await live.ops.execute(live.tenant, awb, Action.REATTEMPT,
                                     {"date": days[2], "slot": "morning"})
    assert (changed.outcome, changed.code) == (Outcome.REFUSED, "ALREADY_BOOKED")

    shipment = await live.client.get_shipment(awb, fresh=True)
    booked = [e for e in shipment["timeline"] if e["event"] == "REATTEMPT_SCHEDULED"]
    assert len(booked) == 1 and shipment["next_attempt"] == choice


@pytest.mark.parametrize("action,payload,event", [
    (Action.ADDRESS, {"line1": "14 Test Block", "landmark": "Bank", "city": "Pune",
                      "pincode": "411021"}, "ADDRESS_UPDATED"),
    (Action.PREPAID, None, "PAYMENT_LINK_SENT"), (Action.RTO, None, "RTO_CONFIRMED"),
    (Action.OPT_OUT, None, "CUSTOMER_OPTED_OUT")])
async def test_other_writes_survive_a_lost_reply(live, action, payload, event):
    awb = (await live.client.create_sandbox_ndr("ADDRESS_ISSUE", "en", "Test User"))["awb"]
    live.transport.drop = 1
    assert (await live.ops.execute(live.tenant, awb, action, payload)).confirmed
    shipment = await live.client.get_shipment(awb, fresh=True)
    assert sum(e["event"] == event for e in shipment["timeline"]) == 1


async def test_full_ingestion_from_the_real_tms(live):
    assert await live.ingestor.poll(live.tenant) == 2000
    awb = (await live.client.create_sandbox_ndr("COD_NOT_READY", "ta", "Test User"))["awb"]
    assert await live.ingestor.poll(live.tenant) == 1
    assert live.database.one("SELECT reason_code FROM shipments WHERE awb=?",
                             (awb,))["reason_code"] == "COD_NOT_READY"
