# Testing

## Commands

```bash
pip install -r requirements-dev.txt
pytest -n 4 -m "not live"       # offline, about 20 seconds
RESQ_LIVE_TMS=1 pytest -n 4 -m live  # real sandbox, about 90 seconds
```

Live tests create their own free sandbox tenants. They need no key.

## AWS deployment (23 Dec 2026)

`deploy/check.py` passed 6 of 6 against <https://13-126-32-252.sslip.io> and the live TMS: health, two access checks, a Hinglish booking, a Tamil opt-out and an English return, each recorded once. It was run on the server itself. See [deployment.md](deployment.md).

## New look of the desk (27 Dec 2026)

Only the page's appearance changed, plus one route that serves its fonts. The offline suite now has **1,704 tests, all passing**.

In Chrome, against a simulated delivery system: filters, a booking, personal details, takeover, a team reply, giving the chat back, *Read it now*, the results table and sign-out all worked without a script error. A chat changed in one window showed its new status and messages in another without a reload. Checked at 1440, 1100 and 390 pixels wide without sideways scrolling of the page. Text colours have a contrast of at least 4.5 to 1. The new look is light only.

## Telegram (27 Dec 2026)

The offline suite then had **1,700 tests, all passing**, 24 of them new in `test_telegram.py`; the 24 live TMS tests passed again. They cover a whole chat to a booking, voice notes, STOP, repeated and malformed updates, groups, restarts, lost answers, and that neither the token nor a message appears in the log.

On the live site, Bishal then held one real chat with the bot, by text in Hinglish, up to the booking confirmation.

**Not tested on the real service:** voice notes, STOP, and starting in Hindi or Tamil.

## WhatsApp, voice notes and ranking (25 Dec 2026)

The offline suite had **1,676 tests, all passing**; the 24 live TMS tests passed again. 49 are new, 47 of them in `test_whatsapp.py`.

- Meta and Gemini are simulated from their documentation: signatures, repeated and out-of-order requests, delivery reports, lost answers, an expired token, a restart in the middle of a send.
- A spoken date in English, Hindi and Tamil is read back; a spoken yes books nothing, a typed one books once.
- The phone number was searched for in the whole database and the log, and not found.
- Six protections were removed one at a time (signature, typed yes, silence after STOP, 24 hours, media host, no resend after a lost answer); the tests failed each time.
- The desk was driven in Chrome at 1400 and 390 pixels wide, without script errors. The Caddy size limits were checked with a real Caddy.

On 27 Dec Bishal tried a real Hindi voice note on the live site: it was read correctly.

**Not tested:** WhatsApp on a real phone, and Meta's own servers.

## LLM reading almost every message (23 Dec 2026)

The offline suite then had **1,627 tests, all passing**; the 24 live tests passed again, without an LLM. The LLM is simulated in all of them.

- The 300 pilot and 181 further conversations are replayed with an LLM that names one meaning per message, as the real one must. The first run lost an insult in 6 of the 300; abuse now stays with the rules.
- Wrong labels: none of the 18 books against a customer who objects. This test found that a wrong "confirm" could book when the rules understood nothing. A write now needs both.
- Slow and invalid answers leave the rules in charge. STOP, a bare yes and addresses are not sent.
- Five protections were removed one at a time; the tests failed each time.

**Not tested:** a whole conversation with a real LLM.

## LLM provider work (23 Dec 2026)

The offline suite then had **1,034 tests, all passing**, 14 of them for request limits, lost connections and continuing an interrupted comparison. The new ones cover each provider's request and response format, one conversation held through all three providers with settings as the only change, and the comparison script. Providers were simulated from their documentation: **no test calls a real model**. The first real run is in [llm-comparison.md](llm-comparison.md).

## Phase 7 results (23 Dec 2026)

| Check | Result |
|---|---|
| Offline suite, with 3 new start-up tests | **964 passed** |
| Live suites: contract, lost replies, ingestion, conversations | **24 passed** |
| `deploy/check.py` through HTTPS, containers against the live TMS | 6 of 6 passed |
| README steps 1 to 4 and 6 in a new clone with newly installed packages | Behaved as written. Step 5, takeover, was run in Chrome in Phase 5 |

One console test failed on the first run. It opened one database in several apps at once, which RESQ now refuses. The test was changed to use separate databases.

The container was replaced between the customer's choice and the yes; the TMS then held one booking. AWS was not tested in this phase. See [deployment.md](deployment.md).

## Phase 6 results (23 Dec 2026)

The offline suite now has **961 tests, all passing**. New: 9 tests of the scorer itself, the 181 unseen conversations as regression tests, and 30 more phrasings, including what is and is not a request to stop. Scores and their limits are in [evaluation.md](evaluation.md).

## Phase 5 results (23 Dec 2026)

| Suite | Tests | Result |
|---|---|---|
| `test_follow_up.py`: one reminder, night hours, voice fallback, both providers | 26 | Passed |
| `test_takeover.py`: ownership, waiting for writes, operator bookings, resume | 10 | Passed |
| `test_console.py`: access, statuses, metrics, masking, simulator | 19 | Passed |
| Earlier suites | 686 | Passed |
| **Offline total** | **741** | **Passed** |
| Live suites, repeated | 24 | Passed |

**In a browser.** The page was driven in Chrome against the live sandbox: five test customers, a booking, a return, a STOP, a reminder, a takeover, a manual reply and a booking by the operator. Layout was checked at 1440, 1366, 900 and 390 pixels wide, and in dark mode. There were no script errors, and HTML typed by a customer appeared as plain text.

**Removed protections.** Eight were removed one at a time. Six were noticed. Two were not: no reminder after a booking, and a local session used from another machine. Tests were added and both removals now fail.

**Not tested.** No real Twilio or Exotel call was placed: requests were checked against a simulated provider, built from the providers' documentation. No screen reader was used. With 2,000 live failed deliveries loaded, the queue and the metrics each answered in about 25 ms; 2,000 *conversations* were not tried.

## Phase 4 results (23 Dec 2026, Python 3.13)

| Suite | Tests | Result |
|---|---|---|
| `test_gold_conversations.py`: 300 pilot conversations replayed to the expected TMS state, simulated TMS | 300 | Passed |
| `test_safety_pii.py`: STOP, masking, prompts, logs, promises, abuse, prompt injection | 78 | Passed |
| `test_multilingual_edge_cases.py`: dates, slots, addresses and mixed languages | 75 | Passed |
| `test_phrasings.py`: the 51 later phrasings described below | 51 | Passed |
| `test_conversation_state.py`: transitions, confirmation, duplicates, restarts, human ownership | 48 | Passed |
| `test_brand_and_pincode.py`: brand permissions, pincode checks | 18 | Passed |
| `test_eval_hooks.py`: endpoint contract and errors | 10 | Passed |
| Phase 3 suites, below | 106 | Passed |
| **Offline total** | **686** | **Passed** |
| `test_live_conversations.py`: complete chats through the evaluation endpoints, live sandbox | 6 | Passed |
| Phase 3 live suites, repeated | 18 | Passed |

Each live conversation loses the reply to its first TMS write on purpose. They cover English, Hindi, Hinglish and Tamil, and re-attempt, address, prepaid, return and opt-out. The test then reads the real shipment and checks that nothing was written twice.

### How to read the 300 out of 300

It is **not an accuracy score**. The parser was developed against these conversations, so the result shows only that they are handled. As a fairer check, 51 new phrasings were written after the parser: **42 of 51 were understood at the first attempt**. The other nine were then fixed. All 51 are now a regression test, so that set is no longer unseen. Claude wrote those phrasings, not real customers. The full evaluation is in [evaluation.md](evaluation.md).

### Not tested

- No real LLM has been called. The LLM path is tested with a simulated provider, including invalid and hostile answers.
- Hindi and Tamil replies have not been reviewed by a native speaker.
- No real WhatsApp message has been sent.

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

**Phase 4.** Eight protections were removed one at a time. The first run noticed six. Two went unnoticed: silence while a person owns the chat, and the check that keeps possibly unmasked text from the LLM. Both protections worked, but no test proved it. Tests were added, and both removals now fail the suite. The other six are STOP handling, the brand check before a write, the customer's yes, masking of prompts, the promise check, and duplicate messages.

**Phase 3.** Eight protections were removed one at a time in a copy of the code. The suite failed each time: read before resend, existing-booking check, after-return check, response comparison, booking sequence, unique database index, disconnect protection, and stale-cache protection.

## Limits of this evidence

- The sandbox's own lost-response behaviour has not been observed, only recreated.
- If the TMS ignored idempotency keys **and** every reconciliation read were stale, a resend could still duplicate. The sandbox honours keys, and no stale read was seen.
- No load test has been run.
