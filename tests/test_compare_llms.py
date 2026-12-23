"""The comparison itself: scoring, failures, choice and rating sheet. Providers are simulated."""

import csv
import json
from datetime import date

import httpx
import pytest

from app.llm import Proposal
from eval import compare_llms as c

ROW = {"id": "x", "language": "en", "state": "AWAITING_RESPONSE", "text": "Friday morning", "intents": ["reschedule"], "day_offset": 2, "slots": ["morning"]}
RIGHT = {"intent": "reschedule", "language": "en", "delivery_date": "2026-12-25", "slot": "morning"}


def test_the_held_out_set_is_complete_and_new():
    rows = c.load("eval/llm_heldout.jsonl")
    assert len({r["id"] for r in rows}) == 160
    assert all(sum(r["language"] == language for r in rows) == 40 for language in c.LANGUAGES)
    known = {t.lower() for name in ("data/sample_conversations.jsonl", *(f"eval/unseen_{x}.jsonl" for x in "abc"))
             for r in c.load(name) for t in r["customer_turns"]}
    assert not known & {r["text"].lower() for r in rows}
    for r in rows:
        assert Proposal(intent=r["intents"][0], language=r["language"], delivery_date=c.expected_day(r), slot=r["slots"][0])


@pytest.mark.parametrize("change,wrong", [({}, set()), ({"intent": "confirm"}, {"intent"}), ({"delivery_date": "2026-12-24"}, {"date"}),
                                          ({"slot": None}, {"slot"}), ({"language": "hi"}, {"language"})])
def test_scoring_of_an_answer(change, wrong):
    score = c.score_proposal(ROW, Proposal(**RIGHT | change))
    assert {k for k in ("intent", "date", "slot", "language") if not score[k]} == wrong
    assert score["understood"] is (not wrong - {"language"})


def test_an_invented_date_is_counted():
    row = ROW | {"day_offset": None, "slots": [None]}
    assert c.score_proposal(row, Proposal(**RIGHT))["invented"] and not c.score_proposal(row, None)["understood"]


def test_scoring_as_resq_uses_the_llm():
    row = ROW | {"text": "blorp"}
    (nothing, _, sent), (other, _, _), (_, _, bare_yes) = c.read_rules([row, ROW | {"text": "tomorrow evening"}, ROW | {"text": "Yes!"}])
    right = Proposal(**RIGHT)
    assert sent and not bare_yes
    good = {"seconds": 1.0, "failures": []}
    assert c.as_used(row, nothing, right, True, good) and c.as_used(row, other, right, True, good)  # the LLM corrects the rules
    assert not c.as_used(row, nothing, None, True, good) and not c.as_used(row, nothing, right, False, good)
    assert not c.as_used(row, nothing, right, True, good | {"seconds": c.LIMIT_S + .1})  # too late to be used
    assert not c.as_used(row, nothing, right, True, good | {"failures": ["503"]})  # RESQ does not ask twice


@pytest.mark.parametrize("text,language,faults", [
    ("Booked for 24 December.", "en", []), (None, "en", ["no_reply"]), ("24 December ko aayega", "hi", ["wrong_script"]),
    ("24 दिसंबर", "hinglish", ["wrong_script"]), ("Booked for 2412", "en", ["missing_date"]), ("எ们的 குழு 24", "ta", ["wrong_script"]),
    ("24 Dec, from Delhivery", "en", ["wrong_company"]), ("24 टीम குழு", "hi", ["wrong_script"]), ("24 Dec, with a refund", "en", ["promise"])])
def test_faults_in_a_reply(text, language, faults):
    assert c.check_reply(text, language, ("24",)) == faults


def test_todays_templates_pass_the_same_checks():
    figures = {name: f for name, _, _, f in c.SITUATIONS}
    assert not [r for r in c.template_replies() if c.check_reply(r["text"], r["language"], figures[r["situation"]])]


def test_chance_is_told_from_a_real_difference():
    assert c.paired_p([True] * 20, [True] * 10 + [False] * 10) < .01
    assert c.paired_p([True, False] * 5, [False, True] * 5) == 1 and c.paired_p([True], [True]) == 1


def result(name, understood, price, invalid=0, p95=1.0, used=None):
    return {"name": name, "_understood": [True] * understood + [False] * (100 - understood),
            "_used": [True] * (used or understood) + [False] * (100 - (used or understood)),
            "invalid_output": {"correct": invalid, "of": 100}, "never_answered": 0, "seconds": {"median": 1.0, "p95": p95},
            "inr_per_1000_conversations": {"now": {"llm_reads_every_message": price}}}


@pytest.mark.parametrize("models,choice", [
    ([result("dear", 92, 90), result("cheap", 90, 10)], "cheap"),            # no measurable difference: price decides
    ([result("dear", 95, 90), result("cheap", 70, 10)], "dear"),             # a real difference: accuracy decides
    ([result("dear", 95, 90, invalid=2), result("cheap", 70, 10)], "cheap"),  # unreliable output
    ([result("dear", 95, 90, p95=9.0), result("cheap", 70, 10)], "cheap"),    # too slow
    ([result("dear", 95, 90, used=52)], "rules only")])                       # no gain in actual use
def test_the_choice_follows_the_rule_set_in_advance(models, choice):
    assert c.recommend(models, [True] * 50 + [False] * 50)["choice"] == choice


ENTRIES = [{"name": "G", "provider": "gemini", "model": "g", "effort": "low"}, {"name": "A", "provider": "anthropic", "model": "a", "effort": "low"}]


def provider(kind, fail_first=(), text=None):
    """Answers every question correctly for ROW, after the given failures."""
    failures = list(fail_first)

    def handle(request):
        if failures:
            return httpx.Response(failures.pop(0), json={"error": "secret-key is wrong"}, headers={"retry-after": "0"})
        body = json.loads(request.content)
        asks_json = "responseFormat" in body.get("generationConfig", {}) or "format" in body.get("output_config", {})
        out = text or (json.dumps(RIGHT) if asks_json else "24 25 December")
        if kind == "gemini":
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": out}]}}],
                                             "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 100}})
        return httpx.Response(200, json={"stop_reason": "end_turn", "content": [{"type": "text", "text": out}],
                                         "usage": {"input_tokens": 1000, "output_tokens": 100}})
    return httpx.MockTransport(handle)


async def run(tmp_path, askers):
    data = tmp_path / "d.jsonl"
    data.write_text(json.dumps(ROW), "utf-8")
    return await c.compare(str(data), askers, {"G": {"now": [1, 10]}, "A": {"now": [1, 10]}}, 100, 2)


async def test_complete_run_with_both_providers(tmp_path):
    report = await run(tmp_path, [c.Asker(e, "secret-key", provider(e["provider"])) for e in ENTRIES])
    for r in report["models"]:
        assert r["understood"]["percent"] == 100 and r["invalid_output"]["correct"] == 0
        # (1000 x $1 + 100 x $10) / 1M x Rs 100 x 2 messages x 1000 conversations
        assert r["inr_per_1000_conversations"]["now"]["llm_reads_every_message"] == 400
    assert "secret-key" not in json.dumps(report) and "| Understood completely |" in c.table(report)


async def test_failures_are_counted_and_not_hidden(tmp_path):
    busy = c.Asker(ENTRIES[0], "k", provider("gemini", fail_first=[503, 500]), wait_s=0)
    broken = c.Asker(ENTRIES[1], "k", provider("anthropic", text="sorry, no JSON"), wait_s=0)
    first, second = (await run(tmp_path, [busy, broken]))["models"]
    assert first["temporary_failures"] == 2 and first["understood"]["correct"] == 1
    assert second["invalid_output"]["correct"] == 1 and second["understood"]["correct"] == 0


async def test_a_refused_key_is_reported_without_showing_it(tmp_path):
    bad = c.Asker(ENTRIES[0], "secret-key", provider("gemini", fail_first=[401]))
    good = c.Asker(ENTRIES[1], "secret-key", provider("anthropic"))
    report = await run(tmp_path, [bad, good])
    assert "401" in report["refused"]["G"] and "secret-key" not in json.dumps(report)
    assert [r["name"] for r in report["models"]] == ["A"]  # the other provider is still measured


def limit_reply(quota, delay="0s"):
    return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}})


PER_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
PER_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"


@pytest.mark.parametrize("response,expected", [
    (limit_reply(PER_MINUTE, "34.5s"), (False, 34.5)), (limit_reply(PER_DAY, "34s"), (True, 34)),
    (httpx.Response(429, text="Quota exceeded, limit: 0, model: x"), (True, None)), (httpx.Response(429, text="limit: 05"), (False, None)),
    (httpx.Response(429, headers={"retry-after": "7"}), (False, 7)), (httpx.Response(429, headers={"retry-after": "3600"}), (True, 3600)),
    (httpx.Response(429, text="<html>"), (False, None))])
def test_reading_a_limit_reply(response, expected):
    assert c.read_limit(response) == expected


def limited(allowed, reply):
    """A provider that answers `allowed` requests, then only sends `reply`. Counts what it received."""
    inner, seen = provider("gemini"), []

    def handle(request):
        seen.append(request)
        if len(seen) > allowed:
            if isinstance(reply, Exception):
                raise reply
            return reply
        return inner.handler(request)
    return httpx.MockTransport(handle), seen


async def test_a_minute_limit_is_waited_out_and_is_not_a_failure(tmp_path):
    inner, replies = provider("gemini"), [limit_reply(PER_MINUTE, "0.2s")] * 3
    transport = httpx.MockTransport(lambda request: replies.pop() if replies else inner.handler(request))
    model = (await run(tmp_path, [c.Asker(ENTRIES[0], "k", transport)]))["models"][0]
    assert model["waits_for_request_limits"] == 3 and model["temporary_failures"] == model["never_answered"] == 0
    assert model["understood"]["correct"] == 1 and model["seconds"]["p95"] < .15  # the wait is not latency


@pytest.mark.parametrize("reply,reason,most", [
    (limit_reply(PER_DAY, "34s"), "request limit", 13), (httpx.Response(429), "request limit", 25),
    (httpx.ConnectError("offline"), "no connection", 22)])
async def test_a_stopped_model_is_not_scored_and_continues_later(tmp_path, reply, reason, most):
    path = tmp_path / "saved.jsonl"
    transport, seen = limited(10, reply)
    asker = c.Asker(ENTRIES[0], "secret-key", transport, wait_s=0, limit_wait_s=0, saved=c.Saved(path))
    report = await run(tmp_path, [asker, c.Asker(ENTRIES[1], "k", provider("anthropic"))])
    assert "10 of 33" in report["unfinished"]["G"] and reason in report["unfinished"]["G"] and len(seen) <= most
    assert [m["name"] for m in report["models"]] == ["A"] and report["recommendation"]["not_compared"] == ["G"]
    assert "G: UNFINISHED" in c.table(report) and "secret-key" not in path.read_text("utf-8")

    transport, seen = limited(99, reply)
    report = await run(tmp_path, [c.Asker(ENTRIES[0], "k", transport, saved=c.Saved(path))])
    assert len(seen) == 23 and report["models"][0]["understood"]["correct"] == 1 and not report["unfinished"]


async def test_saved_failures_stay_and_a_changed_question_is_asked_again(tmp_path):
    path = tmp_path / "saved.jsonl"
    await c.Asker(ENTRIES[0], "k", provider("gemini", fail_first=[500] * 4), wait_s=0, saved=c.Saved(path)).ask_all([("s", "q", None)])
    transport, seen = limited(99, None)
    again = c.Asker(ENTRIES[0], "k", transport, saved=c.Saved(path))
    answers = await again.ask_all([("s", "q", None), ("s", "changed", None)])
    assert answers[0]["text"] is None and answers[1]["text"] and len(seen) == 1  # no second chance after a real failure


async def test_the_pace_of_a_free_key_is_kept():
    asker = c.Asker(ENTRIES[0], "k", provider("gemini"), per_minute=1200)
    started = c.time.monotonic()
    await asker.ask_all([("s", str(i), None) for i in range(7)])
    assert c.time.monotonic() - started >= .3


async def test_a_model_without_a_key_is_named_as_not_measured(tmp_path):
    data = tmp_path / "d.jsonl"
    data.write_text(json.dumps(ROW), "utf-8")
    report = await c.compare(str(data), [c.Asker(ENTRIES[0], "k", provider("gemini"))], {"G": {"now": [1, 10]}}, 100, 2, {"A": "ANTHROPIC_API_KEY"})
    assert "A: NOT MEASURED, ANTHROPIC_API_KEY was not set" in c.table(report)
    assert report["recommendation"]["not_compared"] == ["A"]


def test_rating_sheet_hides_the_authors_and_reads_back(tmp_path):
    sheet = tmp_path / "rate.csv"
    c.write_sheet({"RESQ template": c.template_replies(), "G": c.template_replies()}, sheet)
    rows = list(csv.DictReader(sheet.open(encoding="utf-8-sig", newline="")))
    assert len(rows) == 64 and "RESQ template" not in sheet.read_text("utf-8-sig")
    for row in rows[:20]:
        row |= {"natural_1_to_5": "4", "correct_yes_or_no": "Yes"}
    with sheet.open("w", newline="", encoding="utf-8-sig") as handle:
        out = csv.DictWriter(handle, rows[0])
        out.writeheader()
        out.writerows(rows)
    ratings = c.read_ratings(sheet)
    assert ratings["G, All"]["natural"] == 4 and ratings["G, All"]["correct"]["of"] + ratings["RESQ template, All"]["correct"]["of"] == 20


def test_expected_days_count_from_a_wednesday():
    assert c.TODAY.weekday() == 2 and c.expected_day(ROW) == date(2026, 12, 25)
