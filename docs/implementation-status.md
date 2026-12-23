# Implementation status

Updated 23 Dec 2026, after Phase 6. "Completed" means built and covered by passing tests.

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
| Evaluation of 300 pilot and 181 unseen conversations | [evaluation.md](evaluation.md); 40 also run live |

## Partially completed

| Feature | What is missing |
|---|---|
| LLM understanding | Built and tested with a simulated provider; no real provider connected. RESQ works without it |
| Hindi and Tamil wording | Review by a native speaker |
| Brand rules | The pilot pack gives none, so all requested actions are allowed until `RESQ_BRANDS_FILE` says otherwise |
| Voice fallback | Simulator works. Twilio and Exotel requests are built but no real call was placed. Exotel key presses are not read |
| WhatsApp | No real channel. Messages appear in the console and the simulator only |

## Not implemented

Docker, deployment, walkthrough notes and full README (Phase 7).

## Waiting on something external

| Item | Needed |
|---|---|
| Public GitHub repository | Created by Bishal |
| LLM understanding | Provider choice |
| Deployment | AWS account; no deployment has been attempted |
| TMS webhooks | A public URL |

## Gates

| Gate | Status |
|---|---|
| 1 TMS connectivity | Passed live |
| 2 Pagination | Passed live |
| 3 Rate limiting | Passed in tests, for one process |
| 4 Transient failures | Passed in tests |
| 5 No duplicates after a lost response | Passed in tests and against the live TMS |
| 8 Writes confirmed or reconciled | Passed through live conversations, including lost replies |
| 12 Timeline | Passed: agent, customer, operator and TMS events are recorded and shown |
| 6, 7, 9, 10, 11, 13, 14, 15 | Not signed off; reviewed together at the end |
