"""Compares LLM providers on the same held-out messages, using RESQ's own prompt and checks.

    python -m eval.compare_llms --dry-run        # rules only; needs no key and sends nothing
    python -m eval.compare_llms                  # every model in eval/llm_models.json that has a key
    python -m eval.compare_llms --ratings eval/results/llm_replies_to_rate.csv   # after people have rated

Keys are read from GEMINI_API_KEY and ANTHROPIC_API_KEY, in the environment or in .env. They are
never printed or saved. A full run sends 192 short requests to each model.
"""

import argparse
import asyncio
import csv
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from datetime import date, timedelta
from math import comb
from pathlib import Path
from statistics import mean, median

import httpx
from dotenv import dotenv_values

from app import nlu, replies, safety
from app.config import Settings
from app.llm import SCHEMA, SYSTEM, Proposal, prompt
from app.llm_providers import ask
from app.nlu import Intent

TODAY = date(2026, 12, 23)  # a Wednesday; every expected date in the data counts from here
LANGUAGES = {"en": "English", "hi": "Hindi", "hinglish": "Hinglish", "ta": "Tamil"}
TRIES = 4
LIMIT_S = Settings.model_fields["llm_timeout_s"].default  # RESQ stops waiting after this
RESULTS = Path("eval/results")
SHEET = RESULTS / "llm_replies_to_rate.csv"

# Reply writing is measured because it was asked for. RESQ itself sends reviewed templates only.
WRITE = """You write one WhatsApp message for Dellivery, a parcel delivery company in India.
Write in {language}. {script}
Say everything in "must_say" and nothing beyond it. Be polite, natural and short: at most three sentences.
Never offer money, a discount, a refund or a guarantee. Reply with the message text only."""
SCRIPT = {"en": "", "hi": "Use Devanagari script.", "hinglish": "Use everyday Hindi in Roman letters, as people type it.", "ta": "Use Tamil script."}
THURSDAY = TODAY + timedelta(days=1)
SITUATIONS = [  # name, what the message must say, the template RESQ uses today, its values, figures that must appear
    ("read_back", "Ask the customer to confirm delivery on Thursday 24 December in the evening. It is not booked yet.", "confirm", ("24",)),
    ("booked", "The delivery is booked for Thursday 24 December in the evening. Ask them to keep the phone reachable.", "done_reattempt", ("24",)),
    ("landmark", "Ask which landmark is near their address, for example a shop, school or temple.", "ask_landmark", ()),
    ("no_discount", "A discount or refund is not possible. The order can be delivered again or returned.", "no_promise", ()),
    ("handoff", "A member of the team will look at this and contact them.", "handoff", ()),
    ("not_ordered", "Thank them. Ask them to confirm that nobody at home ordered this and that it should go back to Wakefit.", "confirm_not_ordered", ()),
    ("sunday", "There is no delivery on Sundays. Ask them to choose Thursday 24 or Friday 25 December.", "date_sunday", ("24", "25")),
    ("not_understood", "Apologise that the message was not understood. Ask which day suits them for delivery.", "not_understood", ()),
]


def load(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text("utf-8").splitlines() if line.strip()]


def expected_day(row: dict) -> date | None:
    return None if row["day_offset"] is None else TODAY + timedelta(days=row["day_offset"])


# Scoring

def score_proposal(row: dict, p: Proposal | None) -> dict:
    if p is None:
        return {"intent": False, "date": False, "slot": False, "language": False, "invented": False, "understood": False}
    parts = {"intent": p.intent in row["intents"], "date": p.delivery_date == expected_day(row), "slot": p.slot in row["slots"],
             "language": p.language == row["language"],
             "invented": bool((p.delivery_date and row["day_offset"] is None) or (p.slot and row["slots"] == [None]))}
    return parts | {"understood": parts["intent"] and parts["date"] and parts["slot"]}


def score_rules(row: dict, u: nlu.Understanding) -> bool:
    """The rules may return several meanings, so this is lenient: one of them has to be right. Days and
    times count only when the customer is arranging a delivery. Two possible days are as good as none,
    because the agent then asks which one."""
    if not any(i in u.intents for i in row["intents"]):
        return False
    if Intent.RESCHEDULE not in row["intents"]:
        return True
    day = u.dates[0] if len(u.dates) == 1 else None
    return day == expected_day(row) and u.slot in row["slots"]


def as_used(row: dict, u: nlu.Understanding, p: Proposal | None, sendable: bool) -> bool:
    """What the agent ends up with: the LLM is asked only when the rules find nothing."""
    if u.has(Intent.UNCLEAR) and sendable and p is not None and p.intent != "unclear":
        u = nlu.merge_llm(u, intent=p.as_intent, language=p.language, day=p.delivery_date, slot=p.slot)
    return score_rules(row, u)


def share(values) -> dict:
    values = list(values)
    return {"correct": sum(values), "of": len(values), "percent": round(100 * sum(values) / len(values), 1) if values else None}


def by_language(rows: list[dict], values: list[bool]) -> dict:
    groups = defaultdict(list)
    for row, value in zip(rows, values, strict=True):
        groups[row["language"]].append(value)
    return {language: share(group) for language, group in groups.items()}


def paired_p(first: list[bool], second: list[bool]) -> float:
    """Exact McNemar test: could chance explain the difference on the same messages?"""
    only_first = sum(a and not b for a, b in zip(first, second, strict=True))
    only_second = sum(b and not a for a, b in zip(first, second, strict=True))
    n, k = only_first + only_second, min(only_first, only_second)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n) if n else 1.0


def check_reply(text: str | None, language: str, figures: tuple[str, ...]) -> list[str]:
    """Faults a program can find. Whether it sounds natural is for people to judge."""
    if not text:
        return ["no_reply"]
    faults = []
    right_script = {"en": text.isascii() or not (nlu.has_devanagari(text) or nlu.has_tamil(text)), "ta": nlu.has_tamil(text),
                    "hi": nlu.has_devanagari(text), "hinglish": not (nlu.has_devanagari(text) or nlu.has_tamil(text))}[language]
    if not right_script:
        faults.append("wrong_script")
    if any(not re.search(rf"(?<!\d){f}(?!\d)", text) for f in figures):
        faults.append("missing_date")
    if safety.promises_something(text):
        faults.append("promise")
    if len(text) > 400:
        faults.append("too_long")
    return faults


# Asking

class Refused(Exception):
    """The provider rejects the key, the model or the request itself. Repeating will not help."""


class Asker:
    def __init__(self, entry: dict, key: str, transport: httpx.AsyncBaseTransport | None = None, wait_s: float = 2.0):
        self.entry, self._key, self._wait = entry, key, wait_s
        self._http = httpx.AsyncClient(timeout=30, transport=transport)
        self._slots = asyncio.Semaphore(3)

    async def ask(self, system: str, content: str, schema: dict | None = None) -> dict:
        """Temporary failures are repeated and counted. An unusable answer is final, as it is in RESQ."""
        failures = []
        async with self._slots:
            for attempt in range(TRIES):
                started = time.perf_counter()
                try:
                    answer = await ask(self._http, self.entry["provider"], model=self.entry["model"], key=self._key,
                                       effort=self.entry["effort"], system=system, content=content, schema=schema)
                    return {"text": answer.text, "in": answer.tokens_in, "out": answer.tokens_out,
                            "seconds": time.perf_counter() - started, "failures": failures}
                except ValueError as exc:
                    return {"text": None, "invalid": str(exc), "seconds": time.perf_counter() - started, "failures": failures}
                except httpx.HTTPStatusError as exc:
                    status = exc.response.status_code
                    failures.append(str(status))
                    if status < 500 and status != 429:
                        detail = exc.response.text[:300].replace(self._key, "[key]")
                        raise Refused(f"refused with status {status}: {detail}") from None
                    asked = exc.response.headers.get("retry-after", "")
                    pause = float(asked) if asked.isdigit() else self._wait * 2**attempt
                except httpx.HTTPError as exc:
                    failures.append(type(exc).__name__)
                    pause = self._wait * 2**attempt
                if attempt < TRIES - 1:
                    await asyncio.sleep(min(pause, 60))
        return {"text": None, "seconds": None, "failures": failures}

    async def aclose(self) -> None:
        await self._http.aclose()


def read_rules(rows: list[dict]) -> list[tuple[nlu.Understanding, str, bool]]:
    """For each message: what the rules understand, its masked text, and whether RESQ would send that to an LLM."""
    out = []
    for row in rows:
        u = nlu.understand(row["text"], TODAY)
        masked, _ = safety.mask(row["text"], spans=u.spans)
        out.append((u, masked, safety.safe_for_llm(masked, u)))
    return out


async def test_model(asker: Asker, rows: list[dict], rules: list) -> dict:
    entry = asker.entry
    answers = await asyncio.gather(*(asker.ask(SYSTEM, prompt(masked, state=row["state"], today=TODAY), SCHEMA)
                                     for row, (_, masked, _) in zip(rows, rules, strict=True)))
    proposals = []
    for answer in answers:
        try:
            proposals.append(Proposal.read(answer["text"]) if answer["text"] else None)
        except ValueError:
            answer["invalid"] = "SCHEMA"
            proposals.append(None)
    jobs = [(name, must, figures, language) for name, must, _, figures in SITUATIONS for language in LANGUAGES]
    written = await asyncio.gather(*(asker.ask(WRITE.format(language=LANGUAGES[language], script=SCRIPT[language]),
                                               json.dumps({"must_say": must})) for _, must, _, language in jobs))
    scores = [score_proposal(row, p) for row, p in zip(rows, proposals, strict=True)]
    used = [as_used(row, u, p, ok) for row, p, (u, _, ok) in zip(rows, proposals, rules, strict=True)]
    seconds = sorted(a["seconds"] for a in answers if a["text"])
    asked = sum(u.has(Intent.UNCLEAR) and ok for u, _, ok in rules) / len(rows)
    faults = [check_reply(a["text"], language, figures) for a, (_, _, figures, language) in zip(written, jobs, strict=True)]
    return {
        "name": entry["name"], "provider": entry["provider"], "model": entry["model"], "effort": entry["effort"],
        "intent": share(s["intent"] for s in scores), "date_and_slot": share(s["date"] and s["slot"] for s in scores),
        "invented_date_or_slot": sum(s["invented"] for s in scores), "language_named": share(s["language"] for s in scores),
        "understood": share(s["understood"] for s in scores), "understood_by_language": by_language(rows, [s["understood"] for s in scores]),
        "rules_then_llm": share(used), "rules_then_llm_by_language": by_language(rows, used),
        "invalid_output": share("invalid" in a for a in answers),
        "never_answered": sum(a["text"] is None and "invalid" not in a for a in answers),
        "temporary_failures": sum(len(a["failures"]) for a in answers + written),
        "seconds": {"median": round(median(seconds), 2), "p95": round(seconds[int(.95 * (len(seconds) - 1))], 2),
                    "over_limit": sum(s > LIMIT_S for s in seconds)} if seconds else None,
        "tokens_per_message": {"in": round(mean(a.get("in", 0) for a in answers)), "out": round(mean(a.get("out", 0) for a in answers))},
        "share_of_messages_sent_to_llm": round(asked, 3),
        "replies_without_faults": share(not f for f in faults),
        "reply_faults": [{"situation": j[0], "language": j[3], "faults": f} for j, f in zip(jobs, faults, strict=True) if f],
        "_understood": [s["understood"] for s in scores], "_used": used,
        "answers": [{"id": row["id"], "answer": p and p.model_dump(mode="json"), "invalid": a.get("invalid"), "seconds": a["seconds"]}
                    for row, p, a in zip(rows, proposals, answers, strict=True)],
        "replies": [{"situation": j[0], "language": j[3], "text": a["text"]} for j, a in zip(jobs, written, strict=True)],
    }


def add_cost(result: dict, prices: dict, usd_inr: float, turns: float) -> None:
    tokens, asked = result["tokens_per_message"], result["share_of_messages_sent_to_llm"]
    result["inr_per_1000_conversations"] = {}
    for period, (usd_in, usd_out) in prices.items():
        every = (tokens["in"] * usd_in + tokens["out"] * usd_out) / 1e6 * usd_inr * turns * 1000
        result["inr_per_1000_conversations"][period] = {"llm_reads_every_message": round(every, 2),
                                                        "only_when_rules_find_nothing": round(every * asked, 2)}


def recommend(results: list[dict], rules: list[bool]) -> dict:
    """The rule set out in docs/llm-comparison.md before any provider was called."""
    reasons = {}
    for r in results:
        unusable = r["invalid_output"]["correct"] + r["never_answered"]
        if unusable > .01 * r["invalid_output"]["of"]:
            reasons[r["name"]] = f"{unusable} answers were missing or invalid (limit 1%)"
        elif r["seconds"]["p95"] > LIMIT_S:
            reasons[r["name"]] = f"slowest 5% took {r['seconds']['p95']} s or more (limit {LIMIT_S:g} s)"
        elif sum(r["_used"]) <= sum(rules) or paired_p(r["_used"], rules) >= .05:
            reasons[r["name"]] = "no reliable gain over the rules alone"
    fit = [r for r in results if r["name"] not in reasons]
    if not fit:
        return {"choice": "rules only", "ruled_out": reasons}
    best = max(fit, key=lambda r: sum(r["_understood"]))
    level = [r for r in fit if paired_p(best["_understood"], r["_understood"]) >= .05]
    cheapest = min(level, key=lambda r: (list(r["inr_per_1000_conversations"].values())[-1]["llm_reads_every_message"], r["seconds"]["median"]))
    return {"choice": cheapest["name"], "most_accurate": best["name"], "not_measurably_worse": [r["name"] for r in level], "ruled_out": reasons}


# Rating by people

def template_replies() -> list[dict]:
    out = []
    for name, _, key, _ in SITUATIONS:
        for language in LANGUAGES:
            when = {"date": replies.say_date(THURSDAY, language), "slot": replies.SLOTS[language]["evening"]}
            values = {"brand": "Wakefit", "options": ", ".join(replies.say_date(THURSDAY + timedelta(days=i), language) for i in (0, 1))}
            if key == "confirm":
                values["summary"] = replies.render("sum_reattempt", language, **when)
            text = replies.render(key, language, **when, **values)
            if key == "not_understood":
                text += " " + replies.render("ask_day", language, **values)
            out.append({"situation": name, "language": language, "text": text})
    return out


def write_sheet(sources: dict[str, list[dict]], sheet: Path) -> None:
    """One reply a row, shuffled, without naming its author. The authors go to a separate file."""
    must = {name: text for name, text, _, _ in SITUATIONS}
    rows = [(author, r) for author, items in sources.items() for r in items if r["text"]]
    random.Random(7).shuffle(rows)
    order = {language: i for i, language in enumerate(LANGUAGES)}
    rows.sort(key=lambda x: (order[x[1]["language"]], x[1]["situation"]))  # stable, so authors stay shuffled
    with sheet.open("w", newline="", encoding="utf-8-sig") as handle:
        out = csv.writer(handle)
        out.writerow(["row", "language", "must_say", "reply", "natural_1_to_5", "correct_yes_or_no", "comment"])
        for number, (_, r) in enumerate(rows, 1):
            out.writerow([number, LANGUAGES[r["language"]], must[r["situation"]], r["text"], "", "", ""])
    sheet.with_suffix(".authors.json").write_text(json.dumps({str(i): a for i, (a, _) in enumerate(rows, 1)}, indent=1) + "\n", "utf-8")


def read_ratings(sheet: Path) -> dict:
    authors = json.loads(sheet.with_suffix(".authors.json").read_text("utf-8"))
    groups = defaultdict(list)
    with sheet.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["natural_1_to_5"].strip():
                score, correct = float(row["natural_1_to_5"]), row["correct_yes_or_no"].strip().lower()
                if not 1 <= score <= 5 or correct not in ("yes", "no"):
                    raise SystemExit(f"Row {row['row']}: give 1 to 5, and yes or no")
                for group in (row["language"], "All"):
                    groups[authors[row["row"]], group].append((score, correct == "yes"))
    return {f"{author}, {group}": {"natural": round(mean(s for s, _ in v), 2), "correct": share(c for _, c in v)}
            for (author, group), v in sorted(groups.items())}


def table(report: dict) -> str:
    def cell(s):
        return f"{s['percent']}% ({s['correct']}/{s['of']})"
    def add(*cells):
        lines.append("| " + " | ".join(cells) + " |")

    def line(label, rules, value):
        add(label, rules, *(value(r) for r in report["models"]))
    lines = []
    add("", "Rules only", *(r["name"] for r in report["models"]))
    add(*["---"] * (2 + len(report["models"])))
    line("Intent", "", lambda r: cell(r["intent"]))
    line("Date and slot", "", lambda r: cell(r["date_and_slot"]))
    line("Invented a date or slot", "", lambda r: str(r["invented_date_or_slot"]))
    line("Understood completely", cell(report["rules"]["understood"]), lambda r: cell(r["understood"]))
    for language, name in LANGUAGES.items():
        if language in report["rules"]["understood_by_language"]:
            line(f"- {name}", cell(report["rules"]["understood_by_language"][language]), lambda r, g=language: cell(r["understood_by_language"][g]))
    line("As RESQ uses it: rules, then LLM", cell(report["rules"]["understood"]), lambda r: cell(r["rules_then_llm"]))
    line("Invalid output", "", lambda r: cell(r["invalid_output"]))
    line("Seconds, median / p95", "", lambda r: f"{r['seconds']['median']} / {r['seconds']['p95']}" if r["seconds"] else "none")
    line("Replies without faults", "", lambda r: cell(r["replies_without_faults"]))
    line("Rs per 1,000 conversations, LLM reads all", "0", lambda r: ", ".join(f"{v['llm_reads_every_message']} {k}" for k, v in r["inr_per_1000_conversations"].items()))
    line("Rs per 1,000 conversations, as RESQ uses it", "0", lambda r: ", ".join(f"{v['only_when_rules_find_nothing']} {k}" for k, v in r["inr_per_1000_conversations"].items()))
    return "\n".join(lines)


async def compare(data: str, askers: list[Asker], prices: dict, usd_inr: float, turns: float) -> dict:
    rows = load(data)
    rules = read_rules(rows)
    alone = [score_rules(row, u) for row, (u, _, _) in zip(rows, rules, strict=True)]
    report = {"data": data, "messages": len(rows), "customer_messages_per_conversation": round(turns, 2), "usd_inr": usd_inr, "rules": {
        "understood": share(alone), "understood_by_language": by_language(rows, alone),
        "found_nothing": sum(u.has(Intent.UNCLEAR) for u, _, _ in rules),
        "misread": [row["id"] for row, ok, (u, _, _) in zip(rows, alone, rules, strict=True) if not ok and not u.has(Intent.UNCLEAR)]}}
    # All models run at the same time, so that network conditions are the same for each.
    results = await asyncio.gather(*(test_model(a, rows, rules) for a in askers), return_exceptions=True)
    report["models"], report["refused"] = [], {}
    for asker, result in zip(askers, results, strict=True):
        if isinstance(result, Refused):
            report["refused"][asker.entry["name"]] = str(result)
        elif isinstance(result, BaseException):
            raise result
        else:
            report["models"].append(result)
    for result in report["models"]:
        add_cost(result, prices[result["name"]], usd_inr, turns)
    if report["models"]:
        report["recommendation"] = recommend(report["models"], alone)
    for result in report["models"]:
        del result["_understood"], result["_used"]
    return report


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", default="eval/llm_heldout.jsonl")
    parser.add_argument("--models", default="eval/llm_models.json")
    parser.add_argument("--dry-run", action="store_true", help="measure the rules alone")
    parser.add_argument("--ratings", help="summarise a rated sheet")
    args = parser.parse_args()
    if args.ratings:
        print(json.dumps(read_ratings(Path(args.ratings)), ensure_ascii=False, indent=1))
        return
    config = json.loads(Path(args.models).read_text("utf-8"))
    keys = {**dotenv_values(".env"), **os.environ}
    chosen = [] if args.dry_run else [m for m in config["models"] if keys.get(m["key"])]
    for missing in sorted({m["key"] for m in config["models"]} - {m["key"] for m in chosen}):
        print(f"Skipped: {missing} is not set" if not args.dry_run else f"Not used: {missing}", file=sys.stderr)
    pilot = load("data/sample_conversations.jsonl")
    turns = sum(len(r["customer_turns"]) for r in pilot) / len(pilot)
    askers = [Asker(m, keys[m["key"]]) for m in chosen]
    try:
        report = await compare(args.data, askers, {m["name"]: m["usd_per_million"] for m in chosen}, config["usd_inr"], turns)
    finally:
        for asker in askers:
            await asker.aclose()
    print(table(report))
    for name, reason in report["refused"].items():
        print(f"{name}: {reason}", file=sys.stderr)
    if not report["models"]:
        return
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "llm_comparison.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", "utf-8")
    write_sheet({"RESQ template": template_replies()} | {r["name"]: r["replies"] for r in report["models"]}, SHEET)
    print(json.dumps(report["recommendation"], indent=1))
    print(f"\nSaved {RESULTS / 'llm_comparison.json'}. For naturalness, ask native speakers to fill in {SHEET}.")


if __name__ == "__main__":
    asyncio.run(main())
