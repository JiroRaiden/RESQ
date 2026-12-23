"""Complete conversations through the evaluation endpoints against the real sandbox.
Run: RESQ_LIVE_TMS=1 pytest -m live"""

import os
from datetime import datetime, timedelta

import httpx
import pytest

from app.config import Settings
from app.main import Services, create_app
from app.operations import IST
from tests.test_live_tms import DropsReplies

pytestmark = [pytest.mark.live, pytest.mark.skipif(
    os.environ.get("RESQ_LIVE_TMS") != "1", reason="set RESQ_LIVE_TMS=1 to call the sandbox")]

TODAY = datetime.now(IST).date()
DAY = next(d for d in (TODAY + timedelta(days=i) for i in (1, 2)) if d.weekday() != 6)
N = f"{DAY.day}/{DAY.month}"




@pytest.mark.parametrize("reason,language,turns,check", [
    ("CUSTOMER_NOT_REACHABLE", "en", [f"Please come on {N} in the evening", "Yes, correct"],
     lambda s: s["next_attempt"] == {"date": DAY.isoformat(), "slot": "evening"}),
    ("FUTURE_DELIVERY_REQUESTED", "hi", [f"{N} को सुबह भेज दीजिए", "हाँ, सही है"],
     lambda s: s["next_attempt"] == {"date": DAY.isoformat(), "slot": "morning"}),
    ("ADDRESS_ISSUE", "ta", ["முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101",
                             "மன்னிக்கவும், 641012", "ஆம், சரி", f"{N} மாலை", "ஆம்"],
     lambda s: s["address"] == {"line1": "Plot 9, Lane 4, Shivaji Colony", "landmark": "Government school",
                                "city": "Coimbatore", "pincode": "641012"} and s["next_attempt"]["slot"] == "evening"),
    ("COD_NOT_READY", "hi", ["Cash nahi tha. Online pay kar sakta hoon kya?", "Haan sahi hai", f"{N} dopahar ko", "haan"],
     lambda s: s["payment_mode"] == "PREPAID_PENDING" and s["next_attempt"]["slot"] == "afternoon"),
    ("CUSTOMER_REFUSED", "hi", ["Maine order hi nahi kiya. Cancel karo", "Haan sahi hai"], lambda s: s["status"] == "RTO_CONFIRMED"),
    ("CUSTOMER_NOT_REACHABLE", "ta", ["நிறுத்து"], lambda s: s["opted_out"] is True and s["status"] == "NDR"),
], ids=["en-slot", "hi-slot", "ta-address", "hinglish-prepaid", "hinglish-not-ordered", "ta-stop"])
async def test_conversation_on_the_real_tms(tmp_path, reason, language, turns, check):
    settings = Settings(_env_file=None, db_path=str(tmp_path / "live.db"), ENABLE_EVAL_HOOKS=True)
    wire = DropsReplies()
    services = Services(settings, tms_transport=wire)
    app = create_app(settings, services)
    app.state.services = services
    key = (await wire.real.post(settings.tms_base_url + "/v1/sandbox/tenants", json={"name": "resq-live-chat"})).json()["api_key"]
    client = services.gateway.client(services.gateway.register(key))
    awb = (await client.create_sandbox_ndr(reason, language, "Test User"))["awb"]
    wire.drop = 1  # the first write succeeds in the TMS, but its reply is lost
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://resq", timeout=90) as http:
        opened = (await http.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})).json()
        assert opened["messages"][0]["text"]
        for text in turns:
            reply = await http.post(f"/api/eval/conversations/{opened['conversation_id']}/messages", json={"text": text})
            assert reply.status_code == 200 and reply.json()["messages"]
    shipment = await client.get_shipment(awb, fresh=True)
    assert check(shipment), shipment
    events = [e["event"] for e in shipment["timeline"]]
    assert len(events) == len(set(events)), f"duplicate write: {events}"
    assert wire.drop == 0
    await services.aclose()
    await wire.real.aclose()
