# Implementation status

Updated 23 Dec 2026, after Phase 3. "Completed" means built and covered by passing tests.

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

## Partially completed

| Feature | What is missing |
|---|---|
| Personal data protection | Masking of chat text, prompts and general logs (Phase 4) |
| Conversations and messages | Tables exist; no logic yet (Phase 4) |
| Reminder | `reminder_sent` column exists; no scheduler (Phase 5) |
| Background work | Polling and recovery functions exist; nothing runs them on a schedule yet |

## Not implemented

Agent, brand permissions, STOP and abuse handling, pincode module, voice fallback (Phase 4–5); operations console and human takeover (Phase 5); evaluation endpoints and the 300-conversation evaluation (Phase 6); Docker, deployment, walkthrough notes and full README (Phase 7).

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
| 8 Writes confirmed or reconciled | Passed at service level; not yet through a conversation |
| 12 Timeline | Partly: events for ingestion and TMS writes only |
| 6, 7, 9, 10, 11, 13, 14, 15 | Not yet |
