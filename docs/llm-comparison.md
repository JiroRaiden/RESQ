# Choosing an LLM provider

**Status, 23 Dec 2026: no provider has been chosen, and no real model has been called.** The comparison is built and tested with simulated providers. Bishal decided to run it with **Gemini only** for now. **Anthropic has not been measured**, so a result from that run says whether Gemini improves on the rules, and nothing about how it compares with Claude.

## What the rules alone achieve

The comparison uses 160 new messages, 40 in each language, that RESQ's rules had not seen. They are deliberately colloquial. Measured with `--dry-run`:

| | Understood completely by the rules |
|---|---|
| All | 88 of 160 (55%) |
| English | 19 of 40 |
| Hindi | 26 of 40 |
| Hinglish | 26 of 40 |
| Tamil | 17 of 40 |

On 46 messages the rules found nothing, so RESQ would ask the LLM. On the other 26 they read something incomplete or wrong, for example "nahi" as a no. RESQ does not ask the LLM about those today.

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
| Cost per 1,000 conversations | Measured tokens × price × 1.66 customer messages, the pilot pack's average. Shown for the LLM reading every message, and for RESQ's current use |

Addresses, landmarks and pincodes are not in the comparison. They are masked before anything reaches an LLM, so the rules extract them whichever provider is used.

RESQ sends customers reviewed templates, never text from an LLM. Reply writing is measured for information, with today's templates on the same sheet, and does not decide the choice.

## How the choice is made

Fixed before any model was called:

1. Rule out a model if more than 1% of its answers are missing or invalid, if its slowest 5% exceed RESQ's 6-second limit, or if it does not reliably improve on the rules alone.
2. Take the model that understands the most messages.
3. Any other model whose result could differ from it by chance (exact McNemar test on the same messages, 5%) counts as equally good. Choose the cheapest of these, at the price that will apply from 1 January 2027.

## Limits

- **Claude wrote the messages and the expected answers, and Claude is one of the candidates.** This may favour it. Before the final decision, have native speakers check `eval/llm_heldout.jsonl`, or run `--data` with real messages.
- 160 messages separate large differences, not small ones: 40 per language is a rough guide.
- The messages must not be used to improve the prompt or the rules, or they stop being a fair test.

## Switching provider

Settings only: `RESQ_LLM_PROVIDER` (`gemini`, `anthropic` or `openai-compatible`), `RESQ_LLM_MODEL`, `RESQ_LLM_API_KEY`. Provider formats live in `app/llm_providers.py`. The same conversation is tested with all three; the state machine, brand rules, date rules and confirmation do not know which one is in use.
