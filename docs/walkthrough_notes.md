# Walkthrough notes

For the three judge conversations. Every claim here points to something that can be shown.

## Before you start

- Run `python3 deploy/check.py https://13-126-32-252.sslip.io` and sign in to the console.
- Create one customer in the simulator and finish a booking, so there is a timeline to open.
- Say early what is not connected: a phone provider, and WhatsApp, which is [built but not live](whatsapp.md) because Meta asks for business verification. [Telegram](telegram.md) is live: judges can chat with <https://t.me/resq_bishal_bot> themselves. One real chat, by text in Hinglish, has been tried; do not claim voice notes there until you have tried one. Gemini is connected on a free key; when it is late or its limit is used up, the rules answer alone.

## 1. "Your agent booked the wrong day. Why?"

*The judge plays the Dellivery operations head.*

**Open with the customer, not the cause.** "That customer waited in for a courier who didn't come. Give me the AWB. First we fix this parcel, then I'll show you exactly where it went wrong."

**Fix the parcel, in the first few minutes**

1. Open the AWB and click *Take over*. The agent goes silent in the backend, not only on screen.
2. The TMS has no cancel call, and it records a new date as a second booking. So do not simply rebook. Karan's team corrects the date in the TMS, or a person approves the second booking knowingly.
3. Tell the customer the corrected date once the TMS shows it.
4. If more than one parcel is affected, set `allow_reschedule` to false for that brand in the brands file and restart. Those chats then go to people. Filter the queue by date and language to find the others.

**Find where it went wrong.** The timeline answers five questions in order:

| Question | Where to look | What a fault here means |
|---|---|---|
| 1. What did the customer write? | Chat thread; the original is stored encrypted | |
| 2. What did RESQ understand? | The summary it sent back, with weekday and date | Different from the message: **wrong extraction** |
| 3. Was it a permitted date? | Rules: not past, not Sunday, inside the TMS window | Forbidden date accepted: **validation failure** |
| 4. What did we ask the customer to confirm? | The customer's reply to that summary, then *Customer confirmed* in the timeline | Summary wrong but customer said yes: **confirmation failure**. No yes: a serious defect in the state machine |
| 5. What reached the TMS? | *Sent to delivery system* shows the date sent, then *Delivery system confirmed* or *Found in delivery system*. Compare with the TMS's own timeline | Different from the summary: **write failure** |

**Do not say "the AI got it wrong".** A misread message is expected; that is why there is a read-back. A wrong booking means at least two layers failed: the reading, and either the check or the confirmation. Name both.

**A likely example, to talk through** (illustrative, it has not happened): on Wednesday a customer writes "kal nahi, parso". A parser that sees only "kal" proposes Thursday. The summary says "Thursday, 24 December". The customer skims it and replies "haan". The reading was wrong, and the read-back was too easy to skim. The date was valid and the TMS did what it was told.

**Correct the cause**

1. Add the customer's exact words to `tests/test_phrasings.py`. The test must fail first.
2. Fix the rule, not the single sentence. Run all offline tests, which include 300 pilot and 181 further conversations.
3. If customers confirm wrong summaries, change the summary: weekday first, or ask for the day instead of "yes".
4. Count it in the false-reschedule rate, and tell Ritu's team what changed.

**A real one we can admit.** During development RESQ read "the sun" as Sunday. A test phrasing caught it before release. In the evaluation, no unseen conversation produced a wrong day, but three saved a correct address with an extra word in front that the customer had confirmed. That is the same pattern: a misreading, plus a read-back that did not catch it.

**If asked "could it book twice?"** Show `tests/test_tms_idempotency.py`. The write is saved before it is sent. When the reply is lost, RESQ reads the shipment, more than once, before it considers sending again. If it still cannot tell, it stops and a person decides. One limit to admit: if the TMS ignored idempotency keys *and* every one of those reads were stale, a resend could still duplicate. We saw neither on the sandbox.

## 2. "You had five days. What did you choose?"

**In one sentence:** the write-back first, because one double booking costs more trust than ten good chats earn.

| Order | Built | Why there |
|---|---|---|
| 1 | TMS client, journal, reconciliation | Karan's warning: a vendor's blind retry put one parcel in a courier's run twice |
| 2 | Agent in four languages with confirmation | This is what rescues parcels |
| 3 | Console and takeover | Ritu asked for one screen; every doubt needs somewhere to go |
| 4 | Evaluation | It found a Tamil opt-out that RESQ had missed |
| 5 | Packaging and these notes | |

**Left out on purpose**

| Not built | Reason |
|---|---|
| First contact by WhatsApp | Needs business verification and approved templates. The connection is built for people who write first, with Meta's test number |
| Several servers | One process keeps the rate limit and locks simple to prove. At 25 requests a minute, the TMS key is the bottleneck, not the server |
| LLM as the decision maker | Rules handled 87% of unseen conversations at no cost, and are testable. An LLM may correct their reading of a message, but nothing is written unless the rules also see the customer's yes |
| Real phone calls | Ritu wants one reminder, then her team. The adapter is built, simulated and off |
| COD eligibility by pincode | The TMS answers for delivery only. RESQ reports `UNKNOWN` instead of guessing |
| Verified operator accounts | One shared password is enough for a pilot room, not for production |

**What we would do next, in order:** real customer messages to measure on; a native review of Hindi and Tamil; a verified WhatsApp number with templates; Dellivery's own login.

**How it grows.** The channel, the LLM and the voice provider sit behind small adapters. More than one server needs a shared limiter and locks, for example in PostgreSQL or Redis; the journal's rule of one open write per shipment already lives in the database.

## 3. "How would you roll this out in week one?"

**Question to answer:** does RESQ lower returns compared with today's calls, without bookings customers did not agree to?

| Part | Design |
|---|---|
| Who | New COD failures from two or three brands that agree. Customers who opted out are excluded from both groups |
| Treatment | RESQ contacts the customer; Ritu's team takes over after one reminder |
| Control (holdout) | Today's process: a phone call from the desk. Not "no contact" |
| Assignment | By customer, from a hash of the phone number, so one person never gets both. Balanced by brand and failure reason |
| Analysis | Everyone counts in the group they were assigned to, including people who never reply |
| Decided in advance | The main measure, the stopping rules and the end date, written down before day 1 |

**Pace.** Day 1: tell desk agents, run RESQ on about 50 parcels with a person reading every chat. Days 2 and 3: 10% of eligible parcels. Days 4 to 7: 50%, if no stopping rule was hit.

**How many parcels.** The client's target is returns falling from 31% to 24%. To detect that difference reliably (80% power, 5% significance) we need about **635 finished parcels in each group**. A smaller improvement, 31% to 26%, needs about 1,280 in each. The brief does not say how many failures arrive per week, so ask Ritu before promising a date.

| Measure | Definition | Known in week one? |
|---|---|---|
| **Return rate (main)** | Parcels returned ÷ all parcels in the group | Partly. Returns take days, so read it when all parcels have closed |
| Rescue rate | Parcels with a confirmed re-attempt ÷ all in the group. The desk's bookings are counted the same way | Yes |
| Re-attempt success | Delivered on the next attempt ÷ re-attempts made | Mostly |
| False-reschedule rate | Bookings that differ from what the customer agreed, plus duplicates ÷ bookings | Yes, by reading a random 100 chats and any complaint |
| Human takeover rate | Conversations taken over ÷ conversations | Yes |
| Median resolution time | Failed attempt to confirmed outcome | Yes |
| Net saving | (Difference in return rate × parcels × ₹175) − messages − AI − extra desk time | Estimate only, until returns close |

**Stop at once and return to calls if** any parcel is booked twice, any message follows a STOP, personal data appears in a log or an AI request, or money is promised. **Pause and review if** more than 1 in 100 bookings is wrong, or opt-outs exceed the limit agreed with the brand.

**What not to claim.** The console's "saved" figure is an estimate: rescued parcels × ₹175, less costs. Some of those customers would have been reached by the desk anyway. Only the difference between the two groups shows what RESQ caused. The ₹1.23 per rescue comes from scripted customers who always answer; the real figure will be higher.

**At the end of the week**, bring Ritu one page: both groups side by side, the uncertainty range on the return rate, ten chats that went badly, and a recommendation to widen, wait or stop.
