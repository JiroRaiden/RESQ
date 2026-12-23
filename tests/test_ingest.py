import logging

from app.db import timeline
from app.operations import Action
from tests.conftest import Rig, TODAY
from tests.fake_tms import FakeTMS


def stored(rig):
    return rig.db.one("SELECT COUNT(*) FROM shipments")[0]


async def test_first_poll_stores_everything_once(tmp_path):
    tms = FakeTMS(TODAY, ndr_count=120)
    rig = Rig(tmp_path / "a.db", tms)
    assert await rig.ingestor.poll(rig.tenant) == 120
    assert await rig.ingestor.poll(rig.tenant) == 0
    assert stored(rig) == 120
    assert rig.events("DLVTEST000000") == ["NDR_INGESTED"]


async def test_new_ndrs_on_the_last_page_cost_few_calls(tmp_path):
    tms = FakeTMS(TODAY, ndr_count=220)
    rig = Rig(tmp_path / "a.db", tms)
    await rig.ingestor.poll(rig.tenant)
    awb = tms.add_ndr("COD_NOT_READY")
    before = len(tms.calls)
    assert await rig.ingestor.poll(rig.tenant) == 1
    assert rig.events(awb) == ["NDR_INGESTED"] and len(tms.calls) - before <= 3


async def test_rows_that_move_while_scanning_are_not_missed(tmp_path):
    tms = FakeTMS(TODAY, ndr_count=200)
    rig = Rig(tmp_path / "a.db", tms)
    client = rig.gateway.client(rig.tenant)
    original, closed = client.list_ndrs, iter(range(200))

    async def list_and_close(page, **kwargs):
        body = await original(page, **kwargs)
        for _ in range(7):  # NDRs close elsewhere between two pages
            tms.shipments[f"DLVTEST{next(closed):06d}"]["status"] = "RTO_CONFIRMED"
        return body
    client.list_ndrs = list_and_close
    await rig.ingestor.poll(rig.tenant)
    known = {r["awb"] for r in rig.db.all("SELECT awb FROM shipments")}
    still_open = {n["awb"] for n in tms.ndrs if tms.shipments[n["awb"]]["status"] == "NDR"}
    assert still_open <= known


async def test_interrupted_first_scan_is_completed_later(tmp_path):
    tms = FakeTMS(TODAY, ndr_count=150)
    rig = Rig(tmp_path / "a.db", tms)
    tms.read_faults.extend(["ok", "ok"] + ["500"] * 5)
    try:
        await rig.ingestor.poll(rig.tenant)
    except Exception:
        pass
    assert 0 < stored(rig) < 150
    await rig.ingestor.poll(rig.tenant)
    assert stored(rig) == 150


async def test_malformed_rows_are_skipped(rig, tms):
    good = tms.ndrs[0]
    rows = [{}, {**good, "customer": None}, {**good, "awb": None}, good]
    assert rig.ingestor.store_many(rig.tenant, rows) == 1


async def test_second_failed_attempt_is_a_new_event(rig, tms):
    row = tms.ndrs[0]
    rig.ingestor.store_many(rig.tenant, [row, {**row, "ndr_id": "NDR2", "attempt_no": 3}])
    assert rig.events(row["awb"]) == ["NDR_INGESTED"] * 2 and stored(rig) == 1


async def test_personal_data_is_only_in_the_encrypted_vault(rig, tms, caplog):
    caplog.set_level(logging.DEBUG)
    awb = tms.ndrs[0]["awb"]
    await rig.ingestor.poll(rig.tenant)
    tms.write_faults.append("timeout_after")
    await rig.run(awb, Action.ADDRESS, {"line1": "Flat 77 Secret Towers", "landmark": "Old Mill",
                                        "city": "Mumbai", "pincode": "400021"})
    rig.db.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    raw = open(rig.path, "rb").read()
    for secret in ("Asha Verma", "9167021521", "Civil Lines", "Secret Towers", "Old Mill",
                   "tms_test_key"):
        assert secret.encode() not in raw
        assert secret not in caplog.text
        assert secret not in str(timeline(rig.db, rig.tenant, awb))
    row = rig.db.one("SELECT value_enc FROM pii_vault WHERE awb=? AND token='[PHONE]'", (awb,))
    assert rig.cipher.open(row["value_enc"]) == "9167021521"
