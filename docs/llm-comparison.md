# Choosing an LLM provider

**Status, 23 Dec 2026: Bishal chose Gemini 3.5 Flash-Lite on a free key, for the demonstration with made-up customers only.** The free-tier run below is the final comparison; there will be no paid run for now. What that leaves open:

- **It is a decision against the rule set in advance**, which says "rules only", because the model was too slow. The reason to accept that here: a late answer costs at most 6 seconds of waiting, then RESQ uses the rules alone. Even with the late answers left out, the result was 142 of 160 against 88.
- **It is not a comparison of providers.** Anthropic was not measured and Gemini 3.8 Flash did not finish. Nothing here says Flash-Lite is the best choice, only that it improves on the rules.
- **It is not a choice for real customers.** That needs a paid key, because Google may use free-tier content, and a new latency measurement.
- **Free limits are small**: reportedly 10 to 15 requests a minute and 500 a day. Above them RESQ uses the rules alone.

## Final result, free Gemini key

Run by Bishal from a home PC in India on 23 Dec 2026. The answers are in [`llm_comparison_free_tier.json`](../eval/results/llm_comparison_free_tier.json).

| | Rules only | Gemini 3.5 Flash-Lite |
|---|---|---|
| Intent | | 159 of 160 |
| Date and slot | | 159 of 160 |
| Invented a date or slot | | 0 |
| **Understood completely, LLM reads every message** | 88 of 160 (55%) | **158 of 160 (98.8%)** |
| - English / Hindi / Hinglish / Tamil, of 40 each | 19 / 26 / 26 / 17 | 40 / 38 / 40 / 40 |
| **As RESQ used it then: LLM only where the rules found nothing** | 88 of 160 (55%) | **131 of 160 (81.9%)** |
| Invalid output | | 0 of 160 |
| **As RESQ uses it now**, answers after 6 seconds not used | 88 of 160 (55%) | **142 of 160 (88.8%)** |
| - the same, had every answer come in time | | 156 of 160 (97.5%) |
| Seconds, median / slowest 5% | | 1.44 / **8.49**; 24 of 160 took over 6 |
| Failed requests that were repeated | | 14, for 192 answers |
| Replies without faults | | 28 of 32 |
| ₹ per 1,000 conversations: reads all / as used then | 0 | 33.62 / 9.65 |

- **The choice rule says "rules only"**, because the slowest 5% took longer than the 6-second limit set in advance. The limit stays as it is. The requests used a free key and a home connection; latency from the server was not measured.
- **Speed now costs more than understanding.** RESQ drops an answer after 6 seconds and uses the rules' reading. 24 answers (15%) were that late, which costs 14 correct readings. Only the 142 takes this into account.
- **142 is still slightly generous.** The 14 failed requests were repeated in the test, while RESQ asks only once. The file does not say which messages they belong to; the script now records that and counts them as not answered.
- **Two messages were misunderstood**, both Hindi: "around twelve in the day" as morning instead of afternoon, and "some day next week, not sure yet" as not knowing who ordered.
- **Written replies are not safe to send unread.** Two called the company "Delhivery", a real courier with a similar name. One Tamil reply began with Chinese characters, and one Hinglish reply contained a Hindi word in Devanagari. The first three passed the original check, which now looks for them. The check also flags a fourth Tamil reply for a promise, wrongly: it says a discount is not possible. RESQ sends reviewed templates only, so no customer could get any of these.
- **Gemini 3.8 Flash is unfinished**: 4 of 192 answers before the request limit stopped it. It has no score.
- Claude wrote the messages and the expected answers. Nobody has rated how natural the replies sound.

### Why 81.9% and not 98.8%

RESQ asked the LLM only when the rules found **nothing**. That was 46 messages, and afterwards all of them were right. On 29 others the rules found **something wrong or incomplete**, so the LLM was never asked:

| What the rules did | Messages | Example |
|---|---|---|
| Wrong meaning | 13 | "I live in a new house now, so your man could not find it", in Hindi and Hinglish, read as a no |
| Missed the time of day | 10 | "Tmrw but pls not before 6" |
| Kept two days | 3 | "Not tomorrow, come the day after", in Hindi, Hinglish and Tamil |
| Wrong time of day | 2 | "anytime after lunch" read as morning |
| Missed the day | 1 | Friday, in Tamil written with Roman letters |

The rules were not changed, because these messages must stay unseen.

### What changed as a result

On 23 Dec 2026 Bishal decided that the LLM should read almost every message. It now also **replaces** the rules' reading of intent, day and time instead of only filling gaps. Details are in [architecture.md](architecture.md).

- An LLM that is always right would now reach 158 of 160 (it is asked about 158). One of the two misses is deliberate: an unusual Tamil yes that only the LLM understands. RESQ asks again, because a write needs the rules to see the yes too.
- With Flash-Lite's saved answers, the new way gives the 142 in the table above, against 122 the old way with the same 6-second limit. The 131 above ignored the limit.
- The cost is close to the "reads all" figure.

## What the rules alone achieve

The comparison uses 160 new messages, 40 in each language, that RESQ's rules had not seen. They are deliberately colloquial. Measured with `--dry-run`:

| | Understood completely by the rules |
|---|---|
| All | 88 of 160 (55%) |
| English | 19 of 40 |
| Hindi | 26 of 40 |
| Hinglish | 26 of 40 |
| Tamil | 17 of 40 |

On 46 messages the rules found nothing. On 29 others they read something incomplete or wrong, for example "nahi" as a no.

This is lower than the 78 to 93% in [evaluation.md](evaluation.md), because it counts single messages. Whole conversations give the customer a second chance, and nothing is booked without a yes.

## How to run it

```bash
# in .env, which git ignores
GEMINI_API_KEY=...

python -m eval.compare_llms --free-tier   # a free Gemini key
python -m eval.compare_llms               # a paid key
```

Every model whose key is set is measured; the results name the others as not measured. For the Claude models, add `ANTHROPIC_API_KEY`.

It sends 192 short, invented messages to each model. Results go to `eval/results/`, without keys. Run it from the place where RESQ will be hosted if you can, because latency depends on distance.

### With a free Gemini key

Google shows the limits of a project only in AI Studio. Third parties [reported](https://www.scriptbyai.com/gemini-api-free-tier-limits/) these in December 2026:

| Model | Requests a minute | Requests a day | A full run of 192 |
|---|---|---|---|
| `gemini-3.5-flash-lite` | 10 to 15 | 500 | About 20 minutes |
| `gemini-3.8-flash` | 5 | **20** | **About 10 days**, or minutes with billing on |

- `--free-tier` keeps to 10 and 5 requests a minute. A limit reply is waited out. It counts neither as a failure of the model nor as latency; the number of waits is reported.
- When the daily limit is used up or the connection is lost, that model stops and is listed as **unfinished, without a score**. Every answer is already saved in `eval/results/llm_answers.jsonl`. Run the same command again to ask only for the missing ones. `--fresh` starts over.
- An invalid answer, or a server error on four tries, is saved too. A rerun gives no second chance.
- Free-tier latency may differ from paid latency. Measure again with a paid key before relying on it.
- Each run writes a new rating sheet, so have replies rated only after the last run.
- Google may use free-tier content to improve its products. That is acceptable for these invented messages and **not for customer messages**: RESQ needs a paid key before it uses Gemini with customers.

## Models

| Model | Setting | USD per million tokens, input / output |
|---|---|---|
| `gemini-3.8-flash`, the first candidate | thinking low | 0.75 / 3.75 until 31 Dec 2026, then **1.50 / 7.50** |
| `gemini-3.5-flash-lite` | thinking low | 0.30 / 2.50 |
| `claude-haiku-5-5` | effort low | 0.10 / 0.50 |
| `claude-sonnet-5-6` | effort low | 2.00 / 10.00 |

Prices were checked on 23 Dec 2026: [Gemini](https://ai.google.dev/gemini-api/docs/pricing), [Claude](https://platform.claude.com/docs/en/about-claude/pricing). ₹92.38 to the dollar. Edit `eval/llm_models.json` to change models or prices. Thinking is billed as output by both.

## What is measured

| Asked for | How |
|---|---|
| Intent accuracy | One of 18 labels, compared with the expected one |
| Extraction accuracy | Date and slot, both right. A date the customer did not give counts as invented |
| Hindi, Hinglish and Tamil | Intent, date and slot all right, for each language |
| Correct and natural replies | A program finds the wrong script, a missing date, promises and excess length. Native speakers rate naturalness on a sheet that does not name the author |
| Invalid structured output | Answers that are cut off, declined, or fail RESQ's own check. No second try |
| Latency | Median and slowest 5%, with all models running at the same time |
| Cost per 1,000 conversations | Measured tokens × price × 1.66 customer messages, the pilot pack's average. Shown for the LLM reading every message, and for the messages RESQ sends |

Addresses, landmarks and pincodes are not in the comparison. They are masked before anything reaches an LLM, so the rules extract them whichever provider is used.

RESQ sends customers reviewed templates, never text from an LLM. Reply writing is measured for information, with today's templates on the same sheet, and does not decide the choice.

## How the choice is made

Fixed before any model was called:

1. Rule out a model if more than 1% of its answers are missing or invalid, if its slowest 5% exceed RESQ's 6-second limit, or if it does not reliably improve on the rules alone.
2. Take the model that understands the most messages.
3. Any other model whose result could differ from it by chance (exact McNemar test on the same messages, 5%) counts as equally good. Choose the cheapest of these, at the price that will apply from 1 January 2027.

## Limits

- **Claude wrote the messages and the expected answers, and Claude is one of the candidates.** This may favour it. Before using an LLM with real customers, have native speakers check `eval/llm_heldout.jsonl`, or run `--data` with real messages.
- 160 messages separate large differences, not small ones: 40 per language is a rough guide.
- The messages must not be used to improve the prompt or the rules, or they stop being a fair test.

## Switching provider

Settings only: `RESQ_LLM_PROVIDER` (`gemini`, `anthropic` or `openai-compatible`), `RESQ_LLM_MODEL`, `RESQ_LLM_API_KEY`. Provider formats live in `app/llm_providers.py`. The same conversation is tested with all three; the state machine, brand rules, date rules and confirmation do not know which one is in use.
