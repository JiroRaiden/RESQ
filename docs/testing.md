# Testing

## Commands

```bash
pip install -r requirements-dev.txt
pytest -m "not live"            # offline, about 1 second
RESQ_LIVE_TMS=1 pytest -m live  # real sandbox, about 2.5 minutes because of the rate limit
```

Live tests create their own free sandbox tenants. They need no key.

## Phase 3 results (23 Dec 2026, Python 3.13)

| Suite | Tests | Result |
|---|---|---|
| `test_tms_contract.py`: Phase 2 findings, simulated TMS | 12 | Passed |
| `test_tms_idempotency.py`: duplicates, lost responses, changed dates, crashes, opt-out | 41 | Passed |
| `test_tms_client.py`: limiter, retries, pagination, cache | 37 | Passed |
| `test_timeline.py`: append-only events, transactions, database locks | 9 | Passed |
| `test_ingest.py`: polling, moving pages, encrypted personal data | 7 | Passed |
| **Offline total** | **106** | **Passed, five runs in a row** |
| `test_tms_contract.py`: the same 12 findings, live sandbox | 12 | Passed |
| `test_live_tms.py`: lost replies and full ingestion, live sandbox | 6 | Passed |

One test failed during development: the first version of the 60-second limiter check. Its simulated clock moved before released callers could record their time. The test clock was fixed; the limiter was not changed.

## How the lost response is tested

The sandbox did not lose a response in 88 probe writes, so the tests cause the loss.

1. **Simulated TMS.** It processes the write, then the reply is dropped as a timeout, a 500 or an unreadable body. Each case runs with the TMS honouring the idempotency key and ignoring it. The result is one booking and one request.
2. **Real TMS.** The request reaches the sandbox and is processed, then the test discards the reply. RESQ reads the shipment, finds the booking, and the real timeline shows one entry. The same test covers address, prepaid, RTO and opt-out writes.

The simulation is checked against the sandbox by running the same 12 contract tests on both.

## Do the tests notice a missing protection?

Eight protections were removed one at a time in a copy of the code. The suite failed each time: read before resend, existing-booking check, after-return check, response comparison, booking sequence, unique database index, disconnect protection, and stale-cache protection.

## Limits of this evidence

- The sandbox's own lost-response behaviour has not been observed, only recreated.
- If the TMS ignored idempotency keys **and** every reconciliation read were stale, a resend could still duplicate. The sandbox honours keys, and no stale read was seen.
- No load test has been run.
