import sqlite3
import threading

import pytest

from app.db import Database, add_event, timeline
from app.operations import Action

AWB = "DLVTEST000000"


def add(rig, event="NDR_INGESTED", **metadata):
    with rig.db.transaction() as tx:
        return add_event(tx, rig.tenant, AWB, event, **metadata)


def test_database_settings(rig):
    assert rig.db.one("PRAGMA journal_mode")[0] == "wal"
    assert rig.db.one("PRAGMA foreign_keys")[0] == 1


@pytest.mark.parametrize("sql", ["UPDATE shipment_events SET actor='x'",
                                 "DELETE FROM shipment_events"])
def test_events_cannot_be_changed_or_deleted(rig, sql):
    add(rig)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        rig.db.connection.execute(sql)
    assert len(timeline(rig.db, rig.tenant, AWB)) == 1


def test_event_fields_and_order(rig):
    ids = [add(rig, conversation_id="c1", operation_id="o1", actor="agent", action="rto")
           for _ in range(5)]
    rows = timeline(rig.db, rig.tenant, AWB)
    assert [r["event_id"] for r in rows] == ids
    assert {"event_id", "awb", "at", "actor", "event_type", "metadata_masked",
            "conversation_id", "operation_id"} <= rows[0].keys()


def test_unlisted_metadata_and_types_are_refused(rig):
    with pytest.raises(ValueError):
        add(rig, address="24 Park Street")
    with pytest.raises(ValueError):
        add(rig, event="MADE_UP")


def test_phone_and_email_shapes_are_redacted(rig):
    add(rig, code="call 9167021521 or a@b.com")
    assert timeline(rig.db, rig.tenant, AWB)[0]["metadata_masked"]["code"] \
        == "call [REDACTED] or [REDACTED]"


def test_failed_transaction_leaves_no_event(rig):
    with pytest.raises(RuntimeError):
        with rig.db.transaction() as tx:
            add_event(tx, rig.tenant, AWB, "NDR_INGESTED")
            raise RuntimeError
    assert timeline(rig.db, rig.tenant, AWB) == []


def test_parallel_writers_lose_nothing(rig):
    def work():
        db = Database(rig.path)
        for _ in range(25):
            with db.transaction() as tx:
                add_event(tx, rig.tenant, AWB, "NDR_INGESTED")
        db.close()
    threads = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(timeline(rig.db, rig.tenant, AWB)) == 100


async def test_index_allows_one_unresolved_write_per_shipment(rig, tms):
    tms.write_faults.extend(["500_before"] * 3)
    await rig.run(AWB, Action.RTO)
    with pytest.raises(sqlite3.IntegrityError):
        rig.ops._create(rig.tenant, AWB, Action.RTO, {}, "f", None, "agent", False)
