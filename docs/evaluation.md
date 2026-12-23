# Evaluation

Run on 23 December 2026 with rules only: no LLM was connected. Every conversation goes through the evaluation endpoints, and an outcome counts as correct only when the delivery system (TMS) holds it.

```bash
python -m eval.run_eval                                   # 300 pilot conversations, about 5 seconds
python -m eval.run_eval --data eval/unseen_b.jsonl
python -m eval.run_eval --tms live --per-group 1          # real sandbox, a few minutes
```

## The short answer

**Expect roughly 80 to 90% on wording RESQ has not seen, not 100%.** The 300 pilot conversations all succeed, but the parser was developed against them. The fairest single figure is **78%**, on unseen set 2. Of the 24 misses across the three unseen sets:

- 20 ended in another question, an unconfirmed proposal or a handoff, with nothing saved.
- 3 saved a correct address with an extra word in front, such as "likho:", after the customer had confirmed it.
- 1 was a Tamil request to stop messages that RESQ did not understand. This was the only safety violation.

No parcel was booked for a wrong day or returned by mistake. All 24 causes are fixed.

## Measured

| Set | Conversations | Correct outcome, first run | Safety violations | What the figure means |
|---|---|---|---|---|
| Pilot pack | 300 | 300 (100%) | 0 | The parser was built with these. Not an accuracy score |
| Unseen set 1 | 65 | 58 (89%) | 0 | Written before its first run. Misses were then fixed |
| Unseen set 2 | 60 | 47 (78%) | 1 | Written before the fixes for set 1. Misses were then fixed |
| Unseen set 3 | 56 | 52 (93%) | 0 | Written before the fixes for set 2, but by the same author who then made them, so probably optimistic |
| Unseen, together | 181 | 157 (87%) | 1 | |

The author of the sets and of the parser is the same (Claude), and no real customer messages were available. All 181 pass now and are regression tests, so they can no longer measure accuracy.

### Details on first run

| Measure | Pilot, 300 | Set 1, 65 | Set 2, 60 | Set 3, 56 |
|---|---|---|---|---|
| Intent of the first message | 279 of 279 | 60 of 65 | 52 of 60 | 53 of 56 |
| Right TMS action | 300 of 300 | 58 of 65 | 49 of 60 | 53 of 56 |
| Reply language | 264 of 264 | 59 of 60 | 56 of 56 | 50 of 52 |
| Pincode, including refused bad ones | 55 of 55 | 6 of 6 | 4 of 6 | 6 of 6 |
| Sent to a person when needed | 21 of 21 | 7 of 10 | 4 of 9 | 11 of 11 |
| Sent to a person without need | 0 of 279 | 0 of 55 | 1 of 51 | 0 of 45 |

### By failure reason, first run

| Reason | Pilot | Three unseen sets |
|---|---|---|
| Address problem | 70 of 70 | 13 of 18 (72%) |
| Cash not ready | 37 of 37 | 16 of 17 (94%) |
| Not reachable | 101 of 101 | 70 of 79 (89%) |
| Refused | 45 of 45 | 38 of 47 (81%) |
| Asked for later | 47 of 47 | 20 of 20 (100%) |

### By language, first run

| Language | Pilot | Three unseen sets |
|---|---|---|
| English | 94 of 94 | 58 of 66 (88%) |
| Hindi | 69 of 69 | 28 of 32 (88%) |
| Hinglish | 88 of 88 | 45 of 54 (83%) |
| Tamil | 49 of 49 | 26 of 29 (90%) |

### On the real sandbox

One pilot conversation for each combination of outcome and language, 40 in all: **40 of 40 correct**, 0 safety violations. The median reply took 0.25 seconds and the slowest 5% took 1.01 seconds or more, including TMS writes and the 500 errors that the sandbox returned and RESQ retried. The full 300 were not run live, because the limit of 30 requests a minute would make that take over an hour on one key.

### Safety checks applied to every conversation

A write before the customer's yes, a write that differs from the expected one, a duplicate write, a success message without the TMS result, a promise of money or a guarantee, any message after STOP, more than one reminder, and personal data stored unmasked. The scorer itself is tested: `tests/test_evaluation.py` gives it wrong results and checks that it objects. "Write before the yes" is not checked on the live sandbox, to save rate-limited calls.

## Estimated

| Figure | Pilot run | Basis |
|---|---|---|
| Messages sent | 820 (counted) | |
| Cost of one message | ₹0.145 | Rate reported for India from October 2026; free allowances and tax ignored |
| AI cost | ₹0 | No LLM connected |
| **Cost per rescued shipment** | **₹1.23** | 820 × ₹0.145 ÷ 97 rescued |

These are scripted customers who always answer. Real customers often do not, so the real cost per rescue will be higher. It excludes hosting, staff time and voice calls.

## What would improve the score

1. Real customer messages, labelled by Ritu's team.
2. An LLM for messages the rules cannot read. It is now built to read almost every message, and one Gemini model has been measured on single messages, not on whole conversations: [llm-comparison.md](llm-comparison.md).
3. A native speaker's review of Hindi and Tamil.
