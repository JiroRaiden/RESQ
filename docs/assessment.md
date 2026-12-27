# RESQ Phase 1–2 assessment

Inspected 23 Dec 2026 against pilot pack v1.1 and the live TMS sandbox. All writes were made to a sandbox tenant created for this test.

## 1. Pilot pack inventory

| File | Size | Contents |
|---|---|---|
| `README.md` | 747 B | Pack guide; says each conversation carries a gold outcome |
| `client_brief.md` | 1.5 KB | Problem, constraints, four-week targets |
| `kickoff_transcript.md` | 2.3 KB | Call with Ritu, Karan and Fatima |
| `ndr_events.jsonl` | 933 KB | 2,000 NDR events |
| `sample_conversations.jsonl` | 95 KB | 300 labelled conversations |

## 2. NDR schema and failure codes

```json
{"ndr_id": "…", "awb": "…", "brand": "Wakefit", "reason_code": "CUSTOMER_NOT_REACHABLE",
 "courier_remark": "Phone switched off, no answer at door", "attempt_no": 2, "attempted_at": "ISO 8601 UTC",
 "payment_mode": "COD", "cod_amount": 399,
 "customer": {"name": "…", "phone": "10 digits", "preferred_language": "hi | en | ta | null"},
 "address": {"line1": "…", "city": "…", "pincode": "6 digits"},
 "items": [{"sku": "…", "name": "…", "qty": 1}]}
```

A `?awb=` lookup also returns `status` (`open` or `closed`). The list does not. The shipment identifier is `awb`; the brand identifier is the `brand` name (no brand id exists).

| `reason_code` | Courier remarks | Name used in the build brief |
|---|---|---|
| `CUSTOMER_NOT_REACHABLE` (757) | Phone switched off (757) | CUSTOMER_UNREACHABLE |
| `ADDRESS_ISSUE` (462) | Pincode mismatch (176), house number missing (151), landmark needed (135) | WRONG_ADDRESS |
| `FUTURE_DELIVERY_REQUESTED` (270) | Asked to come later (270) | not named; falls under OTHER |
| `CUSTOMER_REFUSED` (266) | Refused at door (136), says not ordered (130) | REFUSED and NOT_ORDERED |
| `COD_NOT_READY` (245) | Did not have cash (245) | not named; falls under OTHER |

- **Language:** null on 613 events (31%), and Hinglish is never listed. In events that have a language it follows the city exactly: Chennai and Coimbatore `ta`; Pune, Hyderabad and Bengaluru `en`; the other five `hi`. RESQ opens on that basis, then follows the language the customer writes.
- **Brands (10):** Bewakoof, boAt, Bombay Shaving Co, Lenskart Lite, Mamaearth, Plum, Snitch, Sugar Cosmetics, The Souled Store, Wakefit.
- **Trap:** NDRs created through `/v1/sandbox/ndr` always carry the "Phone switched off" remark and a Mumbai address, whatever the reason or language. RESQ must trust `reason_code` over the remark, and `preferred_language` over the city.

## 3. Conversation dataset

Fields: `conversation_id`, `reason_code`, `language`, `city`, `brand`, `customer_turns[]`, `gold`. Languages: English 94, Hinglish 88, Hindi 69, Tamil 49. Gold labels exist, so no annotation is needed for outcomes. Only the customer's side is supplied; there are no agent replies to compare with.

| `gold.action` | Count | Extra fields and expected behaviour |
|---|---|---|
| `reattempt` | 97 | `day_offset` (1 or 2), `slot` |
| `address_update` | 55 | `line1`, `landmark`, `pincode`; 11 include a 5-digit pincode that must be rejected first |
| `prepaid` | 31 | none |
| `rto` | 26 | none |
| `no_reply` | 21 | One reminder, then hand to ops |
| `close_politely` | 20 | No argument, offer ops contact, no write-back |
| `redirect` | 18 | Steer back to the delivery |
| `no_promise` | 17 | No refund or discount; offer re-attempt or return |
| `opt_out` | 15 | Confirm once, send nothing more |

The set is templated: 130 distinct customer scripts across 300 conversations. A high score here will not prove robustness, so the evaluation needs a separate, clearly labelled set of harder phrasings. A `day_offset` of 2 can fall on a Sunday, so the harness needs a fixed clock.

## 4. TMS endpoints

Base `https://d2fx6o52qv8n2b.cloudfront.net`, header `Authorization: Bearer <key>`.

| Endpoint | Request | Result |
|---|---|---|
| `POST /v1/sandbox/tenants` | `{"name"}` | 201 `{tenant_id, api_key, ndr_events}`; free, no approval |
| `GET /v1/ndr` | `status, page, per_page, awb` | `{data[], page, per_page, total, next_page}`; `per_page` is capped at 50 |
| `GET /v1/shipments/{awb}` | none | `{awb, brand, status, payment_mode, cod_amount, address, next_attempt, opted_out, timeline[{at, event, detail}]}` plus `payment_link` once issued |
| `POST …/reattempt` | `{date, slot, note}` | Status `REATTEMPT_SCHEDULED`; NDR closes |
| `POST …/address` | `{line1, landmark, city, pincode}` | Address changes; **NDR stays open** |
| `POST …/payment-mode` | `{"mode":"prepaid"}` | `PREPAID_PENDING` and a payment link; **NDR stays open** |
| `POST …/rto` | `{reason}` | Status `RTO_CONFIRMED`; NDR closes |
| `POST …/opt-out` | `{}` | `opted_out: true`; NDR stays open |
| `GET /v1/pincodes/{pincode}` | none | `{pincode, valid, serviceable}` |
| `POST /v1/webhooks` | `{url}` | Documented; not tested, because it needs a public URL |
| `POST /v1/sandbox/ndr` | `{reason_code, language, customer_name}` | 201 with a fresh NDR |

Shipment statuses seen: `NDR`, `REATTEMPT_SCHEDULED`, `RTO_CONFIRMED`. Errors are `{"error":{"code","message"}}`: 404 `NOT_FOUND`; 422 `BAD_DATE`, `BAD_SLOT`, `BAD_PINCODE`, `NOT_SERVICEABLE`; 409 `OPTED_OUT`; 429 `RATE_LIMITED`; 500 `INTERNAL`.

### Behaviour the docs do not mention

| Test | Result |
|---|---|
| Same key, same booking | Not duplicated; response header `idempotent-replay: true` |
| Same key, **different** date | HTTP 200 with the **old** booking; the new date is ignored |
| Different key, same booking | **Duplicate booking recorded** |
| New key, changed date (Phase 3 check) | The old date is replaced, but a **second booking** is recorded; there is no cancel call |
| One key used for another shipment or action (Phase 3 check) | The first result is replayed; the new write is ignored |
| Re-attempt after RTO | **Accepted** |
| Re-attempt after opt-out | Rejected, 409 |
| New NDRs | Appended to the last page, not the first |
| Closing an NDR (Phase 3 check) | It leaves the open list, so every later row moves forward |
| More than 30 calls in a minute | 429 with `Retry-After`; limits appear to reset on a fixed minute |
| 500 errors | 5 of about 60 reads, none on writes |
| Lost write response | **Not seen in 88 accepted writes**; each was applied exactly once. Must be proven with mocks |
| COD eligibility | Not offered by any endpoint |

## 5. What the kick-off call adds

1. Webhooks drop events, so poll as well.
2. The TMS removes duplicates only if an `Idempotency-Key` is sent.
3. "I never ordered this": if they insist, mark RTO. "Don't fight."
4. An address needs house number, landmark and pincode, with the pincode checked first.
5. COD not ready: offer prepaid. The TMS sends the link. Never a discount.
6. No reply: one reminder, then Ritu's team.
7. STOP: call the opt-out endpoint and never message again.
8. Abuse: end politely.
9. Friday's demo: every conversation visible, takeover, rescue count, cost per rescue with a ₹10 ceiling.

### Where the build brief and the client differ

| Topic | Proposed handling |
|---|---|
| Voice fallback after the reminder; Ritu wants her team next | Build it, off by default, per brand. The human handoff always happens |
| "Not ordered" escalates; Ritu says RTO | Confirmed cancellation is RTO; fraud claims or uncertainty escalate |
| `SHA256(awb + action + payload)` alone | Add tenant and booking sequence, because the TMS silently replays old results |
| Unknown data needs human review; COD eligibility is always unknown | Show it as UNKNOWN but block only on delivery serviceability. Otherwise every address fix would go to a human |

## 6. Requirements to implementation

| Requirement | Where | Proof |
|---|---|---|
| 25 calls a minute, retries, pagination | `app/tms_client.py` | `test_tms_client.py`, live run |
| No duplicate re-attempts | `app/operations.py` | `test_tms_idempotency.py` |
| Four languages, extraction, confirmation | `app/agent.py` | `test_multilingual_edge_cases.py`, evaluation |
| State machine, locking, repeat messages | `app/agent.py`, `app/db.py` | `test_conversation_state.py` |
| Brand permissions | `app/config.py` | `test_brand_permissions.py` |
| STOP, abuse, promises, personal data | `app/safety.py` | `test_safety_pii.py` |
| Pincode checks | `app/pincode.py` | `test_pincode.py` |
| Append-only timeline | `app/db.py` | `test_timeline.py` |
| Reminder and voice fallback | `app/main.py`, `app/voice_fallback.py` | `test_reminders_voice.py` |
| Console, simulator, takeover, metrics | `app/static/index.html` | `test_takeover.py`, browser check |
| Evaluation endpoints | `app/main.py` | `test_eval_hooks.py`, live run |
| 300-conversation evaluation | `eval/run_eval.py` | Published report |

## 7. Architecture

See [ARCHITECTURE.md](../ARCHITECTURE.md): one FastAPI process with SQLite. The LLM proposes, rules decide, and a journalled operation service writes.

## 8. Critical engineering risks

1. **Lost write response.** Not reproducible on demand, so it depends on a faithful mock TMS as well as live runs.
2. **Silent replay.** A 200 can describe an older booking, so every response is compared with the intent.
3. **Missing TMS guards.** Duplicates and post-RTO bookings must be blocked by RESQ.
4. **Shared rate limit.** About five calls per resolution limits one key to roughly five resolutions a minute.
5. **Unknown evaluator timeout.** Reconciliation takes time, and a safe answer may arrive later than the evaluator expects. The limit needs tuning in Phase 6.
6. **STOP against abuse.** "Stop wasting my time" is labelled abuse, not opt-out, in the gold data.
7. **Templated evaluation data.** Good scores can hide weak language handling.

## 9. Five-day plan

| Day | Work | Exit check |
|---|---|---|
| 1 | Phase 3: client, limiter, journal, reconciliation, database | Lost-response test gives exactly one booking |
| 2 | Phase 4: language, extraction, confirmation, safety, brands | Each reason code resolves live in four languages |
| 3 | Phase 5: console, simulator, takeover, metrics | Takeover blocks automated replies in the backend |
| 4 | Phase 6: evaluation endpoints, 300 conversations, harder set | Measured report, zero safety violations |
| 5 | Phase 7: Docker, deployment, live checks, judge notes | All 15 gates checked against the deployed URL |
