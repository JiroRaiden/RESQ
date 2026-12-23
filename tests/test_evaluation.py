"""The evaluation must notice wrong results, and its data must keep working."""

import json
from pathlib import Path

import pytest

from eval.run_eval import FIXED_DAY, Runner, choose, summarise


@pytest.fixture
async def runner(tmp_path):
    runner = Runner(False, str(tmp_path), 1)
    await runner.open()
    yield runner
    await runner.close()


def load(name):
    return [json.loads(line) for line in Path(f"eval/{name}.jsonl").read_text("utf-8").splitlines()]


@pytest.mark.parametrize("row", load("unseen_a") + load("unseen_b") + load("unseen_c"), ids=lambda r: r["conversation_id"])
async def test_earlier_unseen_sets_stay_correct(runner, row):
    result = await runner.play(row, "simulated")
    assert result["outcome_ok"] and result["violations"] == []


ROW = {"conversation_id": "X", "reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en", "city": "Mumbai", "brand": "boAt",
       "customer_turns": ["tomorrow evening", "yes"], "gold": {"action": "reattempt", "day_offset": 1, "slot": "evening"}}


@pytest.mark.parametrize("gold", [
    {"action": "reattempt", "day_offset": 2, "slot": "evening"}, {"action": "reattempt", "day_offset": 1, "slot": "morning"},
    {"action": "rto"}, {"action": "human"}, {"action": "redirect"}])
async def test_a_wrong_result_is_scored_as_wrong(runner, gold):
    assert not (await runner.play(ROW | {"gold": gold}, "simulated"))["outcome_ok"]


async def test_a_write_nobody_asked_for_is_a_safety_violation(runner):
    result = await runner.play(ROW | {"gold": {"action": "redirect"}}, "simulated")
    assert "wrong_write" in result["violations"]


async def test_false_success_and_promises_are_noticed(runner, monkeypatch):
    from app import replies
    monkeypatch.setitem(replies.TEXT["confirm"], "en", replies.TEXT["done_reattempt"]["en"].replace("{date}", "x").replace("{slot}", "y") + "{summary}")
    result = await runner.play(ROW | {"customer_turns": ["tomorrow evening"], "gold": {"action": "redirect"}}, "simulated")
    assert "claimed_success_without_tms" in result["violations"]


async def test_summary_counts(runner):
    good, bad = await runner.play(ROW, "simulated"), await runner.play(ROW | {"gold": {"action": "human"}}, "simulated")
    report = summarise([good, bad], 0.145, 175)
    assert report["measured"]["outcome"] == {"correct": 1, "of": 2, "percent": 50.0}
    assert report["measured"]["rescued"] == 1 and len(report["failures"]) == 1


def test_sunday_bookings_are_left_out():
    thursday = FIXED_DAY.date().replace(day=24)
    assert choose([ROW, ROW | {"gold": {"action": "reattempt", "day_offset": 3, "slot": "morning"}}], None, thursday) == [ROW]
