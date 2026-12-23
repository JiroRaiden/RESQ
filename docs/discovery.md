# RESQ discovery

RESQ (Recovery and Engagement System for Quick Delivery) turns failed cash-on-delivery attempts into a confirmed next step. Sources: the pilot pack v1.1 and live tests of the TMS sandbox on 23 Dec 2026. Field-level schemas are in [assessment.md](assessment.md).

## Stakeholders

| Who | What they need |
|---|---|
| Ritu Malhotra, Head of Last-Mile Operations | Lower RTO, one screen for every conversation, cost per rescued shipment (above ₹10 she needs "a story for finance") |
| Fatima, NDR desk lead (40 agents, Gurugram) | House number, landmark and pincode collected correctly; polite endings with abusive customers |
| Karan, TMS engineer | An `Idempotency-Key` on every write; polling, because webhooks drop events |
| Legal | No phone numbers or addresses in third-party AI logs; no messages after STOP |
| Brands (10 in the data) | Nobody promises refunds, discounts or free delivery |
| Customers and couriers | A reply in the customer's language; never two bookings for one parcel |

## Current workflow and bottlenecks

A delivery fails, the NDR reaches a spreadsheet, an agent phones the customer, and the outcome is entered by hand.

- The desk reaches about 35% of customers, usually after the courier has marked the parcel for return.
- Hindi, Hinglish and Tamil replies need different agents.
- Pincodes are "wrong very often", and the TMS rejects those Dellivery does not serve.
- A vendor's blind retry last quarter put the same parcel in a courier's run twice.

## Failure categories (2,000 events, all COD)

| TMS `reason_code` | Events | Share | Recovery path |
|---|---|---|---|
| `CUSTOMER_NOT_REACHABLE` | 757 | 37.9% | Agree a new date and slot |
| `ADDRESS_ISSUE` | 462 | 23.1% | Collect address, landmark, pincode; check pincode; then offer a slot |
| `FUTURE_DELIVERY_REQUESTED` | 270 | 13.5% | Agree a new date and slot |
| `CUSTOMER_REFUSED` | 266 | 13.3% | Ask once, respect the answer, confirm return |
| `COD_NOT_READY` | 245 | 12.3% | Switch to prepaid (TMS issues the link) or agree a slot |

"Never ordered" is not a code. It is a courier remark on 130 of the 266 refusals.

## Business impact

About 18% of COD shipments fail first time, and each RTO costs ₹150–200 (₹175 used here). The client target is RTO from 31% to below 24% in four weeks. If that rate is measured on NDR shipments, 7 points on 2,000 NDRs is 140 fewer returns, or about ₹24,500 before AI and messaging costs. The brief does not state the denominator, so confirm it with Ritu.

## Success metrics

| KPI | Definition | Target |
|---|---|---|
| NDR-to-RTO conversion | NDRs that end `RTO_CONFIRMED` ÷ NDRs closed in the cohort | Below 24% (baseline 31%) |
| Re-attempt first-pass success | RESQ-booked re-attempts delivered on the next attempt ÷ those attempted | Above 70% |
| Rescue rate | NDRs with a TMS-verified re-attempt ÷ NDRs contacted. Shown as "recovery booked" until a delivery scan exists | Set from week-one holdout |
| Median time-to-resolution | Median of (TMS-verified outcome time − `attempted_at`) | Under 2 hours |
| Human takeover rate | Conversations with a `HUMAN_TAKEOVER` event ÷ conversations started | Tracked, no client target |
| False-reschedule rate | Bookings whose date, slot or address differs from what the customer confirmed, plus duplicates ÷ bookings | 0 |
| Net ₹ saved per rescue | ₹175 − (AI + messaging cost for all contacted ÷ rescued shipments) | Cost below ₹10 |

Also tracked: first message within 30 minutes of the failed attempt. The seeded events are days old, so on the sandbox this is measured from ingestion.

## Five-day scope

1. **TMS core:** client, limiter, durable write journal, reconciliation, timeline.
2. **Agent:** four languages, extraction, confirmation, safety, brand rules.
3. **Interface:** operations console, customer simulator, human takeover.
4. **Proof:** evaluation endpoints, 300-conversation evaluation, failure tests.
5. **Release:** Docker, deployment, live verification, judge preparation.

## Not in scope

Real WhatsApp delivery, live phone calls, payment processing, courier routing, brand self-service, multi-region or multi-instance hosting, and model training. Voice fallback is a simulator plus a provider adapter, off by default, because Ritu asked for one reminder and then her team.

## Risks and mitigations

| Risk | Mitigation |
|---|---|
| Duplicate booking after a lost response | Journal before sending, stable key, read before retry, stop and escalate if still unclear |
| TMS accepts invalid sequences (it booked a re-attempt after an RTO) | RESQ checks the shipment state before every write |
| Wrong date from "kal" or "parso" | Fixed date rules in IST, repeat the calendar date, require a yes |
| "Stop wasting my time" read as an opt-out, or a real STOP missed | Separate opt-out and abuse rules, both tested |
| Personal data reaching the AI provider or logs | Mask first, tokens only in prompts, leak tests |
| Discount or refund promise | Check every outgoing message; use approved wording on failure |
| Rate limit under load (30 a minute per key) | Shared 25-a-minute limiter, caching, writes ahead of polling |
| New NDRs missed (they land on the last page) | Poll from the last known page plus periodic full scans |
| Pincode answers cover delivery only, not COD | Report COD eligibility as UNKNOWN; never infer it |
