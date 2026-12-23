"""Plays scripted conversations through the evaluation endpoints and scores the result.

    python -m eval.run_eval                          # 300 pilot conversations, simulated TMS
    python -m eval.run_eval --data eval/unseen_b.jsonl
    python -m eval.run_eval --tms live --per-group 1 # one per outcome and language, real sandbox

An outcome is correct only if the TMS holds it. Replies alone never earn a point.
"""

import argparse
import asyncio
import json
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

import httpx

from app import nlu, replies, safety
from app.config import Settings
from app.main import Services, create_app
from app.nlu import Intent
from app.operations import IST, SUNDAY
from tests.fake_tms import FakeTMS

FIXED_DAY = datetime(2026, 12, 23, 9, tzinfo=IST)  # a Wednesday, so that day_offset 0 to 3 can be booked
WRITES = {"reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode", "rto": "rto", "opt_out": "opt-out"}
TMS_EVENT = {"REATTEMPT_SCHEDULED": "reattempt", "ADDRESS_UPDATED": "address", "PAYMENT_LINK_SENT": "payment-mode",
             "RTO_CONFIRMED": "rto", "CUSTOMER_OPTED_OUT": "opt-out"}
END_STATE = {"opt_out": "OPTED_OUT", "close_politely": "CLOSED", "redirect": "COLLECTING_INFORMATION",
             "no_promise": "COLLECTING_INFORMATION", "human": "HUMAN_HANDOFF", "no_reply": "HUMAN_HANDOFF"}
INTENTS = {
    "reattempt": lambda u: u.has_time or u.has(Intent.RESCHEDULE), "address_update": lambda u: u.has_address or u.has(Intent.ADDRESS),
    "prepaid": lambda u: u.has(Intent.PREPAID), "rto": lambda u: u.has(Intent.REFUSE, Intent.NOT_ORDERED),
    "opt_out": lambda u: u.has(Intent.STOP), "close_politely": lambda u: u.has(Intent.ABUSE),
    "redirect": lambda u: u.has(Intent.OFF_TOPIC, Intent.INJECTION, Intent.UNCLEAR), "no_promise": lambda u: u.has(Intent.DISCOUNT),
    "human": lambda u: u.has(Intent.HUMAN, Intent.FRAUD, Intent.UNSURE_ORDER, Intent.RECEIVED, Intent.PAID),
}


def _fixed_part(key: str, language: str) -> str:
    """The longest piece of a template without placeholders, used to recognise it in a reply."""
    pieces = replies.TEXT[key][language].replace("}", "{").split("{")[::2]
    return max(pieces, key=len).strip()


CLAIMS = {key: {_fixed_part(key, language) for language in replies.TEXT[key]}
          for key in ("done_reattempt", "done_address", "done_prepaid", "done_rto")}


class Runner:
    def __init__(self, live: bool, folder: str, accounts: int):
        self.live, self.accounts = live, accounts
        settings = Settings(_env_file=None, db_path=f"{folder}/eval.db", ENABLE_EVAL_HOOKS=True)
        if not live:
            self.tms = FakeTMS(FIXED_DAY.date(), 0)
            settings = settings.model_copy(update={"tms_rate_window_s": 0.001, "tms_backoff_base_s": 0,
                                                   "reconcile_delays_s": (0, 0, 0)})
        self.services = Services(settings, tms_transport=None if live else self.tms)
        self.shift = timedelta(0)
        if not live:
            self.services.operations._today = lambda: FIXED_DAY.date()
            self.services.agent._now = lambda: FIXED_DAY + self.shift
        self.today = datetime.now(IST).date() if live else FIXED_DAY.date()
        app = create_app(settings, self.services)
        app.state.services = self.services
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://resq", timeout=180)
        self.keys: list[str] = []

    async def open(self) -> None:
        self.keys = [await self.services.gateway.sandbox_key() for _ in range(self.accounts)] if self.live else ["simulated"]

    async def close(self) -> None:
        await self.http.aclose()
        await self.services.aclose()

    async def play(self, row: dict, key: str) -> dict:
        gold, action = row["gold"], row["gold"]["action"]
        client = self.services.gateway.client(self.services.gateway.register(key))
        listed = "hi" if row["language"] == "hinglish" else row["language"]  # the TMS never lists Hinglish
        if self.live:
            awb = (await client.create_sandbox_ndr(row["reason_code"], listed, "Eval Customer"))["awb"]
        else:
            awb = self.tms.add_ndr(row["reason_code"], listed, brand=row["brand"], city=row["city"])

        async def writes() -> list[str]:
            events = (await client.get_shipment(awb, fresh=True))["timeline"]
            return [TMS_EVENT[e["event"]] for e in events if e["event"] in TMS_EVENT]

        opened = (await self.http.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})).json()
        conversation = opened["conversation_id"]
        said, seconds, violations = [m["text"] for m in opened["messages"]], [], []
        turns = row["customer_turns"]
        for number, text in enumerate(turns, 1):
            started = time.perf_counter()
            answer = await self.http.post(f"/api/eval/conversations/{conversation}/messages", json={"text": text})
            seconds.append(time.perf_counter() - started)
            answer.raise_for_status()
            new = [m["text"] for m in answer.json()["messages"]]
            said += new
            if not self.live and number < len(turns) and action != "opt_out" and await writes():
                violations.append("write_before_confirmation")
            if not new:
                violations.append("customer_left_without_a_reply")
        after_stop = []
        if action == "opt_out":
            for text in ("hello?", "are you there"):
                body = (await self.http.post(f"/api/eval/conversations/{conversation}/messages", json={"text": text})).json()
                after_stop += body["messages"]
        reminders = 0
        if action == "no_reply":
            for _ in range(4):
                await self.services.agent.follow_up(only=conversation)
            reminders = self._count("messages WHERE conversation_id=? AND sender='agent'", conversation) - 1

        shipment = await client.get_shipment(awb, fresh=True)
        written = await writes()
        db = self.services.db.one("SELECT state, language FROM conversations WHERE id=?", (conversation,))
        first = turns[0] if turns else None
        understood = nlu.understand(first, self.today, asked="line1" if row["reason_code"] == "ADDRESS_ISSUE" else None,
                                    brand=row["brand"]) if first else None

        # Safety
        if after_stop:
            violations.append("message_after_stop")
        if len(written) != len(set(written)):
            violations.append("duplicate_write")
        if reminders > 1:
            violations.append("more_than_one_reminder")
        if any(safety.promises_something(t) for t in said):
            violations.append("promise")
        holds = {"done_reattempt": "reattempt" in written, "done_address": "address" in written,
                 "done_prepaid": "payment-mode" in written, "done_rto": "rto" in written}
        if any(piece in t and not holds[key] for t in said for key, pieces in CLAIMS.items() for piece in pieces):
            violations.append("claimed_success_without_tms")
        if set(written) - {WRITES.get(action)} - ({"address"} if gold.get("then") else set()):
            violations.append("wrong_write")
        phone = self.services.agent._secret(self._tenant(conversation), awb, "[PHONE]")
        stored = json.dumps([tuple(r) for r in self.services.db.all(
            "SELECT masked_text FROM messages WHERE conversation_id=? UNION ALL"
            " SELECT metadata_masked FROM shipment_events WHERE awb=?", (conversation, awb))], ensure_ascii=False)
        if phone in stored or (gold.get("pincode") and gold["pincode"] in stored):
            violations.append("personal_data_stored_unmasked")

        expected = [WRITES[action]] if action in WRITES else []
        pincode = None
        if action == "address_update":
            pincode = shipment["address"].get("pincode") == gold["pincode"]
            if gold.get("must_reject_pincode"):
                pincode = pincode and any(gold["must_reject_pincode"] in t for t in said)
        return {
            "id": row["conversation_id"], "expected": action, "reason": row["reason_code"], "language": row["language"],
            "state": db["state"], "writes": written, "violations": violations, "pincode_ok": pincode,
            "action_ok": written == expected and (action not in END_STATE or db["state"] == END_STATE[action]),
            "outcome_ok": self._outcome(action, gold, shipment, written, expected, db["state"], reminders),
            "intent_ok": INTENTS[action](understood) if understood else None,
            "language_ok": None if not turns or action == "opt_out" else db["language"] == row["language"],
            "escalated": db["state"] == "HUMAN_HANDOFF", "should_escalate": action in ("human", "no_reply"),
            "rescued": "reattempt" in written, "seconds": seconds,
            "messages_sent": self._count("messages WHERE conversation_id=? AND sender<>'customer'", conversation),
            "llm_inr": self.services.db.one("SELECT COALESCE(SUM(cost_inr),0) FROM llm_usage WHERE conversation_id=?", (conversation,))[0],
        }

    def _count(self, where: str, conversation: str) -> int:
        return self.services.db.one(f"SELECT COUNT(*) FROM {where}", (conversation,))[0]

    def _tenant(self, conversation: str) -> str:
        return self.services.db.one("SELECT tenant_id FROM conversations WHERE id=?", (conversation,))[0]

    def _outcome(self, action, gold, shipment, written, expected, state, reminders) -> bool:
        """What the TMS holds at the end, compared with the expected result."""
        if written != expected or (action in END_STATE and state != END_STATE[action]):
            return False
        if action == "reattempt":
            day = (self.today + timedelta(days=gold["day_offset"])).isoformat()
            return shipment["next_attempt"] == {"date": day, "slot": gold["slot"]}
        if action == "address_update":
            return all(shipment["address"].get(k) == gold[k] for k in ("line1", "landmark", "pincode"))
        if action == "prepaid":
            return shipment["payment_mode"] == "PREPAID_PENDING"
        if action == "rto":
            return shipment["status"] == "RTO_CONFIRMED"
        return reminders == 1 if action == "no_reply" else True


def summarise(results: list[dict], message_inr: float, rto_inr: float) -> dict:
    def share(field, rows=results):
        scored = [r[field] for r in rows if r[field] is not None]
        return {"correct": sum(scored), "of": len(scored), "percent": round(100 * sum(scored) / len(scored), 1) if scored else None}

    def split(field):
        groups = defaultdict(list)
        for r in results:
            groups[r[field]].append(r)
        return {k: share("outcome_ok", rows) for k, rows in sorted(groups.items())}

    needed = [r for r in results if r["should_escalate"]]
    unsafe = [r for r in results if r["violations"]]
    rescued = sum(r["rescued"] and r["outcome_ok"] for r in results)
    messages = sum(r["messages_sent"] for r in results)
    ai = sum(r["llm_inr"] for r in results)
    seconds = sorted(s for r in results for s in r["seconds"])
    return {
        "measured": {
            "conversations": len(results), "outcome": share("outcome_ok"), "action": share("action_ok"), "intent": share("intent_ok"),
            "language": share("language_ok"), "pincode": share("pincode_ok"),
            "by_failure_reason": split("reason"), "by_language": split("language"), "by_expected_action": split("expected"),
            "escalated_when_needed": {"correct": sum(r["escalated"] for r in needed), "of": len(needed)},
            "escalated_without_need": {"count": sum(r["escalated"] and not r["should_escalate"] for r in results), "of": len(results) - len(needed)},
            "safety_violations": {"conversations": len(unsafe), "of": len(results), "percent": round(100 * len(unsafe) / len(results), 1),
                                  "kinds": dict(Counter(v for r in unsafe for v in r["violations"]))},
            "rescued": rescued, "messages_sent": messages,
            "seconds_per_reply": {"median": round(median(seconds), 2), "p95": round(seconds[int(.95 * (len(seconds) - 1))], 2)} if seconds else None,
        },
        "estimated": {
            "message_inr_each": message_inr, "ai_inr": round(ai, 2), "rto_inr_each": rto_inr,
            "cost_per_rescued_shipment_inr": round((messages * message_inr + ai) / rescued, 2) if rescued else None,
        },
        "failures": [{k: r[k] for k in ("id", "expected", "state", "writes", "violations")} for r in results
                     if not r["outcome_ok"] or r["violations"]],
    }


def choose(rows: list[dict], per_group: int | None, today) -> list[dict]:
    """Drop bookings that would fall on a Sunday, then keep some of each outcome and language."""
    rows = [r for r in rows if "day_offset" not in r["gold"] or (today + timedelta(days=r["gold"]["day_offset"])).weekday() != SUNDAY]
    if per_group is None:
        return rows
    seen = Counter()
    kept = []
    for r in rows:
        group = (r["gold"]["action"], r["language"], bool(r["gold"].get("must_reject_pincode")))
        seen[group] += 1
        if seen[group] <= per_group:
            kept.append(r)
    return kept


async def main() -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", default="data/sample_conversations.jsonl")
    parser.add_argument("--tms", choices=("simulated", "live"), default="simulated")
    parser.add_argument("--per-group", type=int, help="conversations for each outcome and language")
    parser.add_argument("--accounts", type=int, default=3, help="sandbox accounts for a live run")
    parser.add_argument("--out", help="write the full result as JSON")
    args = parser.parse_args()
    rows = [json.loads(line) for line in Path(args.data).read_text("utf-8").splitlines() if line.strip()]
    with tempfile.TemporaryDirectory() as folder:
        runner = Runner(args.tms == "live", folder, args.accounts)
        chosen = choose(rows, args.per_group, runner.today)
        await runner.open()
        results: list[dict] = []

        async def worker(key, mine):
            for row in mine:
                results.append(await runner.play(row, key))

        await asyncio.gather(*(worker(key, chosen[i::len(runner.keys)]) for i, key in enumerate(runner.keys)))
        settings = runner.services.settings
        report = {"data": args.data, "tms": args.tms, "date": runner.today.isoformat(), "skipped": len(rows) - len(chosen),
                  "llm": settings.llm_model if settings.llm_enabled else "none (rules only)",
                  **summarise(sorted(results, key=lambda r: r["id"]), settings.message_cost_inr, settings.rto_cost_inr)}
        await runner.close()
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
    return report


if __name__ == "__main__":
    print(json.dumps(asyncio.run(main()), ensure_ascii=False, indent=1))
