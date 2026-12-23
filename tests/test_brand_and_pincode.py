import json

import pytest
from pydantic import ValidationError

from app.agent import ConvState as S
from app.config import PILOT_BRANDS, BrandConfig, BrandDirectory
from app.pincode import Answer, check_pincode


def test_pilot_brands_and_unknown_brand():
    brands = BrandDirectory()
    assert all(brands.get(name).allows("reattempt") for name in PILOT_BRANDS)
    assert not any(brands.get("Nobody").allows(a) for a in ("reattempt", "address", "payment-mode", "rto"))
    assert not brands.get("Plum").allows("opt-out") and not brands.get("Plum").allows("refund")


def test_brand_file(tmp_path):
    path = tmp_path / "b.json"
    path.write_text(json.dumps([{"name": "Plum", "allow_prepaid": False}]))
    assert not BrandDirectory(str(path)).get("plum").allows("payment-mode")
    path.write_text(json.dumps([{"name": "Plum", "allow_everything": True}]))
    with pytest.raises(ValidationError):
        BrandDirectory(str(path))


@pytest.mark.parametrize("denied,reason,messages", [
    ("allow_reschedule", "CUSTOMER_NOT_REACHABLE", ["tomorrow evening", "yes"]),
    ("allow_address_edit", "ADDRESS_ISSUE", ["Flat 9, Hill Road, near SBI, 400021", "yes"]),
    ("allow_prepaid", "COD_NOT_READY", ["send me a UPI link", "yes"]),
    ("allow_rto", "CUSTOMER_REFUSED", ["I don't want it", "yes"])])
async def test_denied_actions_go_to_a_person(rig, tms, denied, reason, messages):
    rig.brands._brands["wakefit"] = BrandConfig(name="Wakefit", **{denied: False})
    await rig.open(reason)
    await rig.say(*messages)
    assert rig.state == S.HUMAN and tms.writes() == 0


async def test_permission_removed_after_the_summary_still_applies(rig, tms):
    await rig.open()
    await rig.say("tomorrow evening")
    rig.brands._brands["wakefit"] = BrandConfig(name="Wakefit", allow_reschedule=False)
    await rig.say("yes")
    assert rig.state == S.HUMAN and tms.writes() == 0


async def test_unsupported_language_uses_the_brands_first(rig):
    rig.brands._brands["wakefit"] = BrandConfig(name="Wakefit", languages=("en",))
    _, opening = await rig.open(language="ta")
    assert opening.startswith("Hello")


# Pincodes

async def test_four_separate_answers(rig, tms):
    client = rig.gateway.client(rig.tenant)
    known = await check_pincode(client, "400021")
    assert (known.valid_format, known.city, known.serviceable, known.cod_eligible) == (True, "Mumbai", Answer.YES, Answer.UNKNOWN)
    elsewhere = await check_pincode(client, "122001")
    assert elsewhere.city is None and elsewhere.usable
    assert (await check_pincode(client, "999999")).serviceable is Answer.NO


@pytest.mark.parametrize("pincode", ["40002", "4000211", "040021", "4OO021", ""])
async def test_bad_format_needs_no_lookup(rig, tms, pincode):
    check = await check_pincode(rig.gateway.client(rig.tenant), pincode)
    assert not check.usable and tms.calls == []


async def test_unavailable_lookup_is_unknown_and_goes_to_a_person(rig, tms):
    awb, _ = await rig.open("ADDRESS_ISSUE")
    tms.read_faults.extend(["500"] * 5)
    await rig.say("Flat 9, Hill Road, near SBI, 400021")
    assert rig.state == S.HUMAN and tms.writes() == 0
    event = rig.db.one("SELECT metadata_masked FROM shipment_events WHERE event_type='PINCODE_CHECKED'")
    assert json.loads(event[0])["serviceable"] == "UNKNOWN"


async def test_city_follows_the_pincode_and_is_asked_when_unknown(rig, tms):
    awb, _ = await rig.open("ADDRESS_ISSUE")
    assert "Which city" in await rig.say("Flat 9, Hill Road, near SBI, 122001")
    await rig.say("Gurugram", "yes")
    assert tms.shipments[awb]["address"]["city"] == "Gurugram"


async def test_three_bad_pincodes_go_to_a_person(rig, tms):
    await rig.open("ADDRESS_ISSUE")
    await rig.say("Flat 9, Hill Road, near SBI, 40002", "999999", "12345")
    assert rig.state == S.HUMAN and tms.writes() == 0


async def test_wrong_pincode_only_keeps_the_address_on_file(rig, tms):
    awb, _ = await rig.open("ADDRESS_ISSUE", remark="Pincode mismatch")
    assert "108, Civil Lines" in await rig.say("pincode is wrong, it is 400021")
    await rig.say("yes")
    assert tms.shipments[awb]["address"]["pincode"] == "400021"
