# Implementation status

Updated 23 Dec 2026, after the AWS deployment. "Completed" means built and covered by passing tests.

## Completed

| Feature | Evidence |
|---|---|
| Rate limiter, 25 a minute per key, one process | Offline tests; live scan of 2,000 NDRs |
| Retries, backoff, `Retry-After`, timeouts | Offline tests |
| Pagination and ingestion | Offline tests; live scan |
| Shipment read cache, cleared after writes | Offline tests |
| Write journal, fingerprints, shipment locking, leases | Offline and live tests |
| Reconciliation, bounded resends, escalation | Offline and live tests |
| Crash recovery and operator resolution (service functions) | Offline tests |
| Append-only timeline, WAL database | Offline tests |
| Encrypted storage of personal data and API keys | Offline test |
| Conversation agent in English, Hindi, Hinglish and Tamil | Offline tests; live conversations |
| Confirmation before every write; success reported only once verified | Offline and live tests |
| STOP, abuse, prompt injection and promise checks | Offline tests; STOP also live |
| Masking in messages, events, prompts and logs | Offline tests |
| Brand permissions, unknown brand goes to a person | Offline tests |
| Pincode module; COD eligibility is always `UNKNOWN` | Offline tests; live address change |
| Evaluation endpoints, enabled by `ENABLE_EVAL_HOOKS` | Offline and live tests |
| Interrupted writes resumed every 30 seconds | Offline tests |
| Operations console: metrics, queue, filters, thread, timeline, charts | Offline tests; live run in Chrome |
| Human takeover, manual replies, operator bookings, safe resume | Offline tests; live run in Chrome |
| One reminder per conversation, then a person | Offline tests; live run in Chrome |
| Customer simulator in four languages | Offline tests; live run in Chrome |
| NDR polling on a schedule, when `RESQ_TMS_API_KEY` is set | Offline test of one run |
| Docker image and HTTPS set-up for one server | Live on AWS Lightsail at <https://13-126-32-252.sslip.io>; see [deployment.md](deployment.md) |
| One process per database, enforced at startup | Offline test; tried inside the container |
| Evaluation of 300 pilot and 181 unseen conversations | [evaluation.md](evaluation.md); 40 also run live |

## Partially completed

| Feature | What is missing |
|---|---|
| LLM understanding | Adapters for Gemini, Anthropic and OpenAI-compatible hosts, tested with simulated providers; the Gemini one also with a real model in the comparison. It reads almost every message; a write needs the rules to see the yes too. The live site uses Gemini 3.5 Flash-Lite on a free key, for made-up customers only: one message was read as only Gemini reads it, see [deployment.md](deployment.md). No whole conversation with a real model has been recorded and checked step by step |
| LLM provider comparison | Final for now: Gemini 3.5 Flash-Lite on a free key, chosen for the demonstration although it was too slow for the limit set in advance. Gemini 3.8 Flash unfinished, Anthropic not measured. See [llm-comparison.md](llm-comparison.md) |
| Hindi and Tamil wording | Review by a native speaker |
| Brand rules | The pilot pack gives none, so all requested actions are allowed until `RESQ_BRANDS_FILE` says otherwise |
| Voice fallback | Simulator works. Twilio and Exotel requests are built but no real call was placed. Exotel key presses are not read |
| Telegram | Live since 27 Dec, 24 tests: [telegram.md](telegram.md). One real chat, by text in Hinglish, went through to the booking confirmation. Voice notes through the real bot have not been tried |
| WhatsApp | Built for Meta's Cloud API and tested against simulated requests, 47 tests. **Not live:** RESQ was never connected to Meta. On 27 Dec Meta refused to send from the test account (error 131031, "Business Account locked") and asks for business verification, for which there are no documents. Starting a chat with someone who has not written first needs an approved template, which is not built. See [whatsapp.md](whatsapp.md) |
| Voice notes | Tested with a simulated Gemini, and on the live site with one Hindi recording that was read correctly. It was written in Latin letters, so the replies changed from Hindi to Hinglish. Accuracy has not been measured, and no Tamil result is recorded |
| Save these first | Works, and "Contact next 5" follows it. The points are a judgement: the pilot data does not say which parcels were delivered in the end, so they cannot be checked |

## Not implemented

- Correcting a confirmed booking automatically. The TMS has no cancel call, so a change goes to a person unless `RESQ_ALLOW_REBOOKING` is on.
- TMS webhooks. RESQ polls instead, because the TMS team says webhooks drop events.
- Individual operator accounts, and more than one RESQ instance.

## Blocked by an external dependency

| Item | Needed |
|---|---|
| Gemini for real customers | A paid Gemini key and a new latency measurement; also needed to finish 3.8 Flash |
| Comparison with Anthropic | A Claude key. Left out for now by decision |
| Real WhatsApp messages | Business verification by Meta |
| Real phone calls | An account with Twilio or Exotel |

## Gates

| Gate | Result | Evidence |
|---|---|---|
| 1 TMS connectivity | Passed | Live contract tests, 12 of 12; also from inside the container |
| 2 Pagination | Passed | Live scan of all 2,000 failed deliveries; moving and failing pages tested offline |
| 3 Rate limiting | Passed, **one process only** | No 60-second window exceeds the limit (offline, simulated clock). A second process is refused |
| 4 Transient failures | Passed | 429, 500, 502, 503, 504 and timeouts tested offline; real 500s retried in live runs |
| 5 No duplicate after a lost response | Passed | `test_tms_idempotency.py`; on the live TMS with the reply discarded on purpose |
| 6 Four languages | Passed, **not fluently reviewed** | 6 live conversations and 40 live evaluation runs; first-run scores in [evaluation.md](evaluation.md). No native reviewer yet |
| 7 Structured, validated outcomes | Passed | Dates, slots, addresses and pincodes are checked in code before a write |
| 8 Writes confirmed or reconciled | Passed | Customer is told only after the TMS confirms; live, including lost replies |
| 9 STOP | Passed for known wordings | Offline and live. Evaluation found one missed Tamil wording, now fixed; another unknown wording is possible |
| 10 Personal data | Passed | Prompts, logs, events and errors checked in `test_safety_pii.py`. The comparison sent only invented messages to Gemini |
| 11 Human takeover | Passed | Enforced in the backend; `test_takeover.py` and a run in Chrome |
| 12 Timeline | Passed | Append-only in the database; all required event types |
| 13 Evaluation contract | Passed | `test_eval_hooks.py`; over HTTPS with `deploy/check.py`. The judges' own evaluator has not been seen |
| 14 Deploy and demonstrate | Passed | Live at <https://13-126-32-252.sslip.io>; console opened and signed in from a browser. `deploy/check.py` passed 6 of 6 on 23 and 27 Dec, run on the server itself |
| 15 Documentation | Passed | README steps followed in a new clone; commands in the deployment guide run where possible |
