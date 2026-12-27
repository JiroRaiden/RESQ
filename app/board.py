"""Read side of the operations console: the queue, one shipment, and the metrics.

Every figure comes from the journal and the timeline. A booking counts as rescued only
when its TMS write is confirmed or reconciled, never because a conversation says so.
"""

import json
from collections import Counter
from datetime import datetime
from statistics import median

from app.config import Settings
from app.crypto import Cipher
from app.db import Database, timeline

STATUSES = ("ACTIVE", "RESCUED", "RTO_CONFIRMED", "OPTED_OUT", "NEEDS_HUMAN", "CLOSED", "NOT_CONTACTED")
FILTERS = ("reason", "brand", "language")

# "Save these first": fixed points out of 100, chosen by judgement. This is not a prediction:
# the pilot data does not say which parcels were delivered in the end.
VALUE_POINTS = ((1200, 40), (800, 30), (400, 20), (0, 10))  # rupees at stake, points
REPEAT_FAILURE, FIRST_FAILURE = 30, 10
REASON_POINTS = {"FUTURE_DELIVERY_REQUESTED": 30, "CUSTOMER_NOT_REACHABLE": 25, "COD_NOT_READY": 20,
                 "ADDRESS_ISSUE": 20, "CUSTOMER_REFUSED": 5}  # how easily one chat can fix it
OPEN_STATUSES = ("NOT_CONTACTED", "ACTIVE", "NEEDS_HUMAN")

_ROWS = """
SELECT s.tenant_id, s.awb, s.brand, s.reason_code AS reason, s.city, s.cod_amount, s.items_json, s.attempt_no,
       s.attempted_at, s.preferred_language, c.id AS conversation_id, c.state, c.owner, c.reminder_sent, c.deadline_at,
       COALESCE(c.language, s.preferred_language) AS language, COALESCE(c.updated_at, s.ingested_at) AS updated_at,
       (SELECT MIN(created_at) FROM conversations f WHERE f.tenant_id=s.tenant_id AND f.awb=s.awb) AS contacted_at,
       (SELECT MIN(updated_at) FROM tms_operations o WHERE o.tenant_id=s.tenant_id AND o.awb=s.awb
           AND o.action='reattempt' AND o.state IN ('SUCCEEDED','RECONCILED')) AS booked_at,
       (SELECT MIN(updated_at) FROM tms_operations o WHERE o.tenant_id=s.tenant_id AND o.awb=s.awb
           AND o.action='rto' AND o.state IN ('SUCCEEDED','RECONCILED')) AS returned_at,
       (SELECT o.state FROM tms_operations o WHERE o.tenant_id=s.tenant_id AND o.awb=s.awb
           ORDER BY o.state IN ('PENDING','IN_PROGRESS','UNKNOWN','ESCALATED') DESC, o.rowid DESC LIMIT 1) AS last_write,
       (SELECT substr(p.contact, 1, instr(p.contact, ':') - 1) FROM phone_contacts p WHERE p.conversation_id=c.id) AS channel
FROM shipments s LEFT JOIN conversations c ON c.rowid =
     (SELECT MAX(rowid) FROM conversations l WHERE l.tenant_id=s.tenant_id AND l.awb=s.awb)
"""


def _status(row) -> str:
    if row["conversation_id"] is None:
        return "NOT_CONTACTED"
    if row["state"] == "OPTED_OUT":
        return "OPTED_OUT"
    if row["owner"] or row["state"] == "HUMAN_HANDOFF":
        return "NEEDS_HUMAN"
    if row["returned_at"]:
        return "RTO_CONFIRMED"
    if row["booked_at"]:
        return "RESCUED"
    return "CLOSED" if row["state"] == "CLOSED" else "ACTIVE"


def _sync(write_state: str | None) -> str:
    """The console's three words for the journal states."""
    if write_state is None:
        return "NO_WRITES"
    if write_state in ("SUCCEEDED", "RECONCILED"):
        return "SYNCED"
    return {"FAILED": "REJECTED", "ESCALATED": "NEEDS_CHECK"}.get(write_state, "CHECKING")


def priority(cod_amount: int | None, attempt_no: int | None, reason: str) -> dict:
    parts = {"value": next(points for least, points in VALUE_POINTS if max(cod_amount or 0, 0) >= least),
             "attempts": REPEAT_FAILURE if (attempt_no or 1) > 1 else FIRST_FAILURE,
             "reason": REASON_POINTS.get(reason, 10)}
    return {"score": sum(parts.values()), "parts": parts}


def _minutes(start: str | None, end: str | None) -> float | None:
    try:
        return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


def _by_priority(rows: list[dict]) -> list[dict]:
    """Highest score first; among equals, the latest failure."""
    rows = sorted(rows, key=lambda r: r["attempted_at"] or "", reverse=True)
    return sorted(rows, key=lambda r: -r["priority"]["score"])


class Board:
    def __init__(self, db: Database, cipher: Cipher, settings: Settings):
        self._db, self._cipher, self._settings = db, cipher, settings

    def _rows(self, filters: dict) -> list[dict]:
        rows = []
        for raw in self._db.all(_ROWS):
            day = (raw["attempted_at"] or "")[:10]
            if any(filters.get(k) and raw[k] != filters[k] for k in FILTERS):
                continue
            if (filters.get("since") and day < filters["since"]) or (filters.get("until") and day > filters["until"]):
                continue
            if filters.get("awb") and filters["awb"].lower() not in raw["awb"].lower():
                continue
            row = dict(raw)
            row |= {"status": _status(raw), "sync": _sync(raw["last_write"]), "day": day,
                    "items": [str(i.get("name")) for i in json.loads(raw["items_json"])],
                    "priority": priority(raw["cod_amount"], raw["attempt_no"], raw["reason"])}
            rows.append(row)
        return rows

    def to_contact(self, tenant_id: str, count: int) -> list[str]:
        """The parcels nobody has contacted, most worth saving first."""
        rows = [r for r in self._rows({}) if r["tenant_id"] == tenant_id and r["status"] == "NOT_CONTACTED"]
        return [r["awb"] for r in _by_priority(rows)[:count]]

    def queue(self, filters: dict, status: str | None, offset: int, limit: int, *, urgent: bool = False) -> dict:
        rows = self._rows(filters)
        counts = Counter(r["status"] for r in rows)
        chosen = [r for r in rows if status in (None, r["status"])]
        # Chats that need a person, then the latest activity, then parcels nobody has contacted.
        chosen.sort(key=lambda r: r["updated_at"], reverse=True)
        chosen.sort(key=lambda r: {"NEEDS_HUMAN": 0, "NOT_CONTACTED": 2}.get(r["status"], 1))
        if urgent:
            chosen = _by_priority([r for r in chosen if r["status"] in OPEN_STATUSES])
        fields = ("tenant_id", "awb", "brand", "reason", "city", "cod_amount", "items", "language", "status", "sync",
                  "owner", "conversation_id", "updated_at", "attempted_at", "attempt_no", "priority", "channel")
        return {"counts": {s: counts[s] for s in STATUSES}, "total": len(chosen),
                "rows": [{k: r[k] for k in fields} for r in chosen[offset:offset + limit]]}

    def options(self) -> dict:
        return {k: [r[0] for r in self._db.all(f"SELECT DISTINCT {column} FROM shipments WHERE {column} IS NOT NULL ORDER BY 1")]
                for k, column in (("brand", "brand"), ("reason", "reason_code"))}

    def metrics(self, filters: dict) -> dict:
        rows = [r for r in self._rows(filters) if r["contacted_at"]]
        keys = {(r["tenant_id"], r["awb"]) for r in rows}
        returned = [r for r in rows if r["returned_at"]]
        rescued = [r for r in rows if r["booked_at"] and not r["returned_at"]]
        # Conversations a person has taken over, including earlier ones for the same parcel.
        taken = {(r["tenant_id"], r["awb"]) for r in self._db.all(
            "SELECT DISTINCT tenant_id, awb FROM shipment_events WHERE event_type='HUMAN_TAKEOVER'")} & keys
        cost = self._costs(keys)
        gross = len(rescued) * self._settings.rto_cost_inr
        done = [(r, r["returned_at"] or r["booked_at"]) for r in returned + rescued]
        from_message = [m for r, end in done if (m := _minutes(r["contacted_at"], end)) is not None]
        from_failure = [m for r, end in done if (m := _minutes(r["attempted_at"], end)) is not None]

        def share(n):
            return round(100 * n / len(rows), 1) if rows else None

        def split(field):
            groups: dict[str, Counter] = {}
            for r in rows:
                groups.setdefault(r[field] or "unknown", Counter())[r["status"]] += 1
            return [{"key": k, **{s: c[s] for s in STATUSES[:-1]}} for k, c in sorted(groups.items())]

        return {
            "contacted": len(rows), "resolved": len(done), "rescued": len(rescued), "rescued_pct": share(len(rescued)),
            "rto_confirmed": len(returned), "taken_over": len(taken), "takeover_pct": share(len(taken)),
            "waiting_for_person": sum(r["status"] == "NEEDS_HUMAN" for r in rows),
            "median_minutes": round(median(from_message), 1) if from_message else None,
            "median_minutes_from_failure": round(median(from_failure), 1) if from_failure else None,
            "estimate": {"net_inr": round(gross - sum(cost.values()), 2), "gross_inr": gross,
                         "rto_cost_inr": self._settings.rto_cost_inr, "message_cost_inr": self._settings.message_cost_inr,
                         **{k: round(v, 2) for k, v in cost.items()}},
            "by_reason": split("reason"), "by_language": split("language"), "by_brand": split("brand"), "by_day": split("day"),
        }

    def _costs(self, keys: set) -> dict:
        def total(sql):
            return sum(r["n"] for r in self._db.all(sql) if (r["tenant_id"], r["awb"]) in keys)
        messages = total("SELECT c.tenant_id, c.awb, COUNT(*) n FROM messages m JOIN conversations c ON c.id=m.conversation_id"
                         " WHERE m.sender<>'customer' GROUP BY 1, 2")
        llm = total("SELECT c.tenant_id, c.awb, SUM(cost_inr) n FROM llm_usage u JOIN conversations c ON c.id=u.conversation_id"
                    " GROUP BY 1, 2")
        calls = total("SELECT c.tenant_id, c.awb, COUNT(*) n FROM voice_calls v JOIN conversations c ON c.id=v.conversation_id"
                      " WHERE v.simulated=0 AND v.status IN ('PLACED','UNKNOWN') GROUP BY 1, 2")
        return {"messages_inr": messages * self._settings.message_cost_inr, "ai_inr": llm,
                "calls_inr": calls * self._settings.call_cost_inr}

    def shipment(self, tenant_id: str, awb: str, *, reveal: bool = False) -> dict | None:
        """Everything known about one parcel. Personal data stays masked unless `reveal`."""
        row = next((r for r in self._rows({"awb": awb}) if r["awb"] == awb and r["tenant_id"] == tenant_id), None)
        if row is None:
            return None
        secrets = {r["token"]: r["value_enc"] for r in self._db.all(
            "SELECT token, value_enc FROM pii_vault WHERE tenant_id=? AND awb=?", (tenant_id, awb))} if reveal else {}

        def shown(token, otherwise):
            return self._cipher.open(secrets[token]) if token in secrets else otherwise

        messages = [{"id": m["id"], "sender": m["sender"], "at": m["created_at"],
                     "text": shown(f"message:{m['id']}", m["masked_text"]), "spoken": bool(m["spoken"]),
                     "delivery": m["delivery"], "delivery_code": m["code"]}
                    for m in self._db.all(
                        "SELECT m.*, o.state AS delivery, o.code, v.message_id IS NOT NULL AS spoken FROM messages m"
                        " JOIN conversations c ON c.id=m.conversation_id LEFT JOIN phone_outbox o ON o.message_id=m.id"
                        " LEFT JOIN voice_notes v ON v.message_id=m.id"
                        " WHERE c.tenant_id=? AND c.awb=? ORDER BY m.rowid", (tenant_id, awb))]
        writes = [{"id": o["id"], "action": o["action"], "state": o["state"], "sync": _sync(o["state"]), "code": o["code"],
                   "sends": o["sends"], "at": o["updated_at"],
                   "details": self._cipher.open(o["payload_enc"]) if o["action"] != "address" or reveal else {}}
                  for o in self._db.all("SELECT * FROM tms_operations WHERE tenant_id=? AND awb=? ORDER BY rowid", (tenant_id, awb))]
        call = self._db.one("SELECT v.* FROM voice_calls v WHERE conversation_id=?", (row["conversation_id"],))
        fields = ("tenant_id", "awb", "brand", "reason", "city", "cod_amount", "items", "language", "status", "sync", "state",
                  "owner", "conversation_id", "attempted_at", "attempt_no", "reminder_sent", "deadline_at", "priority", "channel")
        return {**{k: row[k] for k in fields}, "revealed": reveal, "messages": messages, "writes": writes,
                "customer": {"name": shown("[CUSTOMER_NAME]", "[CUSTOMER_NAME]"), "phone": shown("[PHONE]", "[PHONE]"),
                             "address": shown("[ADDRESS]", "[ADDRESS]")},
                "call": {k: call[k] for k in ("id", "provider", "simulated", "status", "digit")} if call else None,
                "timeline": [{"at": e["at"], "actor": e["actor"], "type": e["event_type"], "data": e["metadata_masked"]}
                             for e in timeline(self._db, tenant_id, awb)]}
