"""Plays all 300 pilot conversations against the simulated TMS and compares its final state
with the supplied gold outcome."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.agent import ConvState
from tests.conftest import TODAY

ROWS = [json.loads(line) for line in Path("data/sample_conversations.jsonl").read_text("utf-8").splitlines()]


@pytest.mark.parametrize("row", ROWS, ids=[r["conversation_id"] for r in ROWS])
async def test_pilot_conversation(rig, tms, row):
    gold, action = row["gold"], row["gold"]["action"]
    listed = None if row["language"] == "hinglish" else row["language"]  # the TMS never lists Hinglish
    awb, _ = await rig.open(row["reason_code"], listed, brand=row["brand"], city=row["city"])
    replies = [await rig.say(turn) for turn in row["customer_turns"]]
    ship, writes = tms.shipments[awb], [p.rsplit("/", 1)[1] for m, p in tms.calls if m == "POST"]
    if action == "reattempt":
        day = (TODAY + timedelta(days=gold["day_offset"])).isoformat()
        assert ship["next_attempt"] == {"date": day, "slot": gold["slot"]} and writes == ["reattempt"]
    elif action == "address_update":
        assert {k: ship["address"][k] for k in ("line1", "landmark", "pincode")} \
            == {k: gold[k] for k in ("line1", "landmark", "pincode")}
        assert ship["address"]["city"] == row["city"] and writes == ["address"]
        if gold["must_reject_pincode"]:
            assert gold["must_reject_pincode"] in replies[0]
    elif action == "prepaid":
        assert ship["payment_mode"] == "PREPAID_PENDING" and writes == ["payment-mode"]
        assert ship["payment_link"] in replies[-1]
    elif action == "rto":
        assert ship["status"] == "RTO_CONFIRMED" and writes == ["rto"]
    elif action == "opt_out":
        assert ship["opted_out"] and writes == ["opt-out"] and rig.state == ConvState.OPTED_OUT
        assert await rig.say("hello?") is None
    else:
        assert writes == [] and ship["status"] == "NDR"
        assert rig.state == {"close_politely": ConvState.CLOSED,
                             "no_reply": ConvState.AWAITING_RESPONSE}.get(action, ConvState.COLLECTING)
    if row["customer_turns"] and action != "opt_out":
        language = rig.db.one("SELECT language FROM conversations")["language"]
        assert language == row["language"]
