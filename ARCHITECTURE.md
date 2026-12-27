# RESQ architecture

Status: built. For what is tested, partial or waiting, see [implementation-status.md](docs/implementation-status.md). Statements marked "verified" were tested against the live sandbox on 23 Dec 2026.

Contents: [diagram](#1-system-overview), [components](#2-components), [message flow](#3-message-data-flow), [conversation states](#4-conversation-lifecycle), [TMS writes](#5-tms-transaction-lifecycle), [data model](#6-data-model), [failures](#7-failure-recovery), [security](#8-security-boundaries), [deployment](#9-deployment), [trade-offs](#10-trade-offs).

## 1. System overview

One FastAPI process, one SQLite file, one static web console. A single process keeps the rate limiter, conversation locks and background jobs correct without extra infrastructure.

```mermaid
flowchart TB
  TMS[("Dellivery TMS")]
  subgraph RESQ["RESQ process"]
    ING["Ingestion poller"]
    ORCH["Agent orchestrator<br/>state machine"]
    SAFE["Safety<br/>STOP, abuse, masking, outbound check"]
    NLU["Language understanding<br/>LLM with rule fallback"]
    RULES["Business rules<br/>dates, brand, pincode"]
    OPS["Operation service<br/>journal and reconciliation"]
    CLIENT["TMS client<br/>limiter, retries, cache"]
    JOBS["Jobs<br/>reminder, handoff"]
    API["HTTP API<br/>evaluation and operations"]
    DB[("SQLite WAL")]
  end
  LLM["LLM provider"]
  CUST["Customer chat"]
  DESK["Operations console"]
  CUST --> API
  DESK --> API
  API --> ORCH
  JOBS --> ORCH
  ORCH --> SAFE
  SAFE --> NLU
  NLU -->|masked text only| LLM
  NLU --> RULES
  RULES --> OPS
  OPS --> CLIENT
  ING --> CLIENT
  RULES -->|pincode lookup| CLIENT
  CLIENT <--> TMS
  ING --> DB
  ORCH --> DB
  OPS --> DB
```

## 2. Components

| File | Responsibility | Must never |
|---|---|---|
| `app/main.py` | Routes, startup, background jobs | Hold business rules |
| `app/tms_client.py` | All TMS traffic: limiter, timeouts, retries, pagination, cache | Decide whether a write is allowed |
| `app/operations.py` | Write journal, reconciliation, escalation | Resend a write without reading first |
| `app/agent.py` | Conversation stages and state machine | Call the TMS directly |
| `app/safety.py` | STOP, abuse, masking, vault access, outbound checks | Send raw personal data to the LLM |
| `app/config.py` | Settings and per-brand permissions | Accept overrides from the LLM |
| `app/pincode.py` | Format, recognition, serviceability, COD eligibility | Guess a missing answer |
| `app/db.py` | Schema, transactions, event log | Update or delete events |
| `app/voice_fallback.py` | Provider adapter and simulator | Report a simulated call as real |
| `app/phone_chat.py` | Inbox, outbox and recordings of phone channels | Decide what to say, or store a recording |
| `app/telegram.py`, `app/whatsapp.py` | How each channel receives and sends: [telegram.md](docs/telegram.md), [whatsapp.md](docs/whatsapp.md) | Log a token or a phone number |

## 3. Message data flow

```mermaid
flowchart LR
  IN["Customer message"] --> LOCK["Lock conversation<br/>drop duplicates"]
  LOCK --> HUM{"Human owns it?"}
  HUM -->|yes| STORE["Store, no automated reply"]
  HUM -->|no| STOP{"Opt-out?"}
  STOP -->|yes| OPT["Opt out in TMS<br/>confirm once"]
  STOP -->|no| MASK["Mask personal data"]
  MASK --> UND["Language, intent, entities"]
  UND --> VAL["Validate against rules"]
  VAL -->|missing or invalid| ASK["Ask for that item only"]
  VAL -->|complete| CONF["Summarise and ask for a yes"]
  CONF -->|next message is yes| ACT["Journalled TMS write"]
  ACT -->|verified| DONE["Confirm to customer"]
  ACT -->|unclear| HAND["Human handoff"]
```

A STOP received while a human owns the conversation is still honoured.

**Understanding combines rules and an optional LLM.** The rule-based parser reads every message and handles dates, slots, addresses, pincodes and intent in all four languages. If an LLM is connected, it also reads the message, and its reading of the intent, day and time replaces that of the rules. It is not asked about STOP, prompt injection, a bare yes or no, or an answer to an address question. Addresses always come from the rules, and so do fraud, abuse, discount and human requests that the rules noticed. **A write needs both:** what was read back is carried out only if the rules and the LLM each see the customer's yes; otherwise RESQ asks again. The LLM sees masked text only, and it may return only an intent, a language, a date and a slot as strict JSON. The application validates each field, and the customer still has to confirm. Text that may hold an address the masking missed is not sent; the customer is asked instead. If the LLM is off, invalid or takes more than 6 seconds, the rules are used alone.

**Customers never see text written by the LLM.** Every reply comes from a reviewed template in `app/replies.py`.

## 4. Conversation lifecycle

```mermaid
stateDiagram-v2
  [*] --> INITIATED
  INITIATED --> CONTACTED: opening message sent
  CONTACTED --> AWAITING_RESPONSE
  AWAITING_RESPONSE --> COLLECTING_INFORMATION: details missing
  AWAITING_RESPONSE --> VALIDATING_INFORMATION: details present
  COLLECTING_INFORMATION --> VALIDATING_INFORMATION
  VALIDATING_INFORMATION --> COLLECTING_INFORMATION: invalid value
  VALIDATING_INFORMATION --> AWAITING_CONFIRMATION
  AWAITING_CONFIRMATION --> COLLECTING_INFORMATION: customer corrects it
  AWAITING_CONFIRMATION --> ACTION_PENDING: customer says yes
  ACTION_PENDING --> RESCHEDULED: re-attempt verified
  ACTION_PENDING --> ADDRESS_UPDATED: address verified
  ACTION_PENDING --> RESOLVED: prepaid verified
  ACTION_PENDING --> RTO_CONFIRMED: return verified
  ACTION_PENDING --> HUMAN_HANDOFF: result unclear
  ADDRESS_UPDATED --> COLLECTING_INFORMATION: offer a slot
  RESOLVED --> COLLECTING_INFORMATION: offer a slot
  AWAITING_RESPONSE --> HUMAN_HANDOFF: no reply after one reminder
  AWAITING_RESPONSE --> CLOSED: abuse, polite end
  HUMAN_HANDOFF --> AWAITING_RESPONSE: operator resumes automation
  RESCHEDULED --> CLOSED
  RTO_CONFIRMED --> CLOSED
  OPTED_OUT --> [*]
  CLOSED --> [*]
```

`OPTED_OUT` and `HUMAN_HANDOFF` can be entered from any state before `CLOSED`; the diagram shows only the main routes. A transition table in code rejects anything else.

Why a slot is offered after an address or payment change: the TMS leaves the NDR **open** and the shipment in `NDR` after both writes (verified). Without a re-attempt, the parcel is not going anywhere. The change itself is still written as soon as the customer confirms it.

| Situation | Behaviour |
|---|---|
| "Never ordered" | Ask once whether someone at home ordered it. A confirmed "cancel" becomes RTO, as Ritu asked. Fraud claims or uncertainty go to a human |
| Abuse | One calm message with the desk's contact, no TMS write, close |
| Off-topic | Steer back to the delivery; hand off after repeated attempts |
| Discount or refund request | No promise; offer a re-attempt or a return. A brand can choose a handoff instead |
| Several changes at once | One summary and one yes, then the writes run in order: address, prepaid, re-attempt |
| Three unclear or invalid answers in a row | Handoff to a person |
| Brand does not allow the action, or brand unknown | Handoff to a person. Checked again just before the write |
| Sunday or out-of-window date | Say why and offer valid dates. Never move the date silently |
| "5 baje" | Map to a TMS slot and read the slot back. Slot hours are not in the TMS docs, so the mapping is configurable |
| No reply | One reminder, then a human. Voice fallback runs only if switched on |

## 5. TMS transaction lifecycle

```mermaid
stateDiagram-v2
  [*] --> PENDING: journal row committed
  PENDING --> IN_PROGRESS: pre-write state read, request sent
  IN_PROGRESS --> SUCCEEDED: 200 and response matches intent
  IN_PROGRESS --> FAILED: 4xx rejection
  IN_PROGRESS --> UNKNOWN: timeout, 5xx or mismatch
  UNKNOWN --> RECONCILED: a read shows the operation
  UNKNOWN --> IN_PROGRESS: reads clear, resend same key
  UNKNOWN --> ESCALATED: still unclear after limit
  SUCCEEDED --> [*]
  RECONCILED --> [*]
  FAILED --> [*]
  ESCALATED --> RECONCILED: later read or operator
  ESCALATED --> FAILED: operator, TMS agrees
```

```mermaid
sequenceDiagram
  participant A as Agent
  participant O as Operation service
  participant T as TMS
  A->>O: Book 24 Dec, evening
  O->>T: GET shipment (pre-write state)
  O->>O: Save operation as IN_PROGRESS
  O->>T: POST reattempt with key and reference
  T->>T: Booking saved
  T--xO: Response lost
  O->>O: Mark UNKNOWN, no resend
  loop Bounded reads with growing delay
    O->>T: GET shipment, bypass cache
    T-->>O: Timeline
  end
  O->>O: Reference found, mark RECONCILED
  O-->>A: Confirmed, tell the customer
```

Rules:

1. **Key.** `SHA256(awb + action + canonical_payload)` as specified, with one addition: a tenant and a booking sequence number. The sandbox answers a repeated key with the *original* result and HTTP 200, even when the payload differs (verified). Without a sequence number, a customer who moves from evening to morning and back to evening would be told "done" while the TMS still held morning. A retry reuses the sequence number; only a new customer confirmation increases it. The TMS shares keys across shipments and actions (verified), so a 200 is also checked for the right AWB.
2. **Fingerprint.** The TMS copies a re-attempt `note` and an RTO `reason` into the shipment timeline (verified). RESQ puts a short operation reference there, so a read can identify *this* write. Address and payment changes are matched on the resulting state and new timeline entries.
3. **Stale reads.** One clean read is not proof of failure. RESQ makes several spaced reads before a resend, and the resend uses the same key.
4. **Proof.** A 200 counts only if the returned date, slot, address or status matches the intent.
5. **Pre-write checks.** Writes are refused if the shipment is opted out or returned. A repeat of the current booking sends nothing. The TMS does not do this: it accepted a duplicate booking under a new key and a re-attempt after an RTO (verified).
6. **Changed dates.** The TMS has no cancel call, and a new date is recorded as a second booking (verified). While an earlier write is unresolved, a changed date is blocked. After a confirmed booking it goes to a person, unless `RESQ_ALLOW_REBOOKING=true`.
7. **One unresolved write per shipment.** A unique database index enforces this across processes, and a time-limited lease decides who may act on it. Opt-out has its own lane, so an unclear booking never delays a STOP.
8. **Restart.** `PENDING` rows are checked against the TMS again and then sent. `IN_PROGRESS` rows are treated as `UNKNOWN` and reconciled.

`ESCALATED` is added to the suggested states so that an unclear write is never filed as a failure. It keeps blocking new writes until a read or an operator settles it, and an operator cannot settle it against what the TMS shows.

### Limiter, retries and polling

- The limiter is a sliding window of 25 requests per 60 seconds, **per API key and local to one process**. It does not protect several instances, so RESQ runs as one process. A shared store would be needed to scale out.
- Priority is customer writes and their checks, then customer reads, then polling.
- Reads retry on 429, 500, 502, 503, 504 and timeouts with exponential backoff, jitter and `Retry-After`. Writes retry directly only on 429, which is rejected before processing, or when no connection was made. Every other unclear write goes through reconciliation.
- Pagination follows `next_page` until null. New NDRs are added on the **last** page, and closing one moves later rows forward (verified). The poller therefore reads backwards from the last page, so that moving rows cannot be skipped. A full scan of 2,000 events is 40 calls, so it takes over a minute at 25 a minute.
- A resolved conversation needs about four or five calls, so one key supports roughly five resolutions a minute. This is the main capacity limit.

## 6. Data model

The schema is in `app/db.py`. This diagram leaves out some columns.

```mermaid
erDiagram
  shipments ||--o{ conversations : has
  conversations ||--o{ messages : contains
  shipments ||--o{ pii_vault : protects
  conversations ||--o{ tms_operations : triggers
  shipments ||--o{ shipment_events : records
  conversations ||--o{ llm_usage : costs
  tms_tenants ||--o{ shipments : owns
  tms_tenants ||--o{ opt_outs : honours
  shipments ||--o{ ingested_ndrs : "came from"
  conversations ||--o| voice_calls : "may lead to"
  messages ||--o| voice_notes : "was spoken"
  messages ||--o| phone_outbox : "sent through"
  phone_contacts |o--o| conversations : "chats in"
  phone_contacts ||--o{ phone_inbox : wrote
  shipments {
    text tenant_id PK
    text awb PK
    text ndr_id
    text brand
    text reason_code
    text attempted_at
    text ingested_at
  }
  tms_tenants {
    text id PK
    blob api_key_encrypted
    text last_full_scan_at
  }
  conversations {
    text id PK
    text awb FK
    text state
    text language
    text owner
    blob slots_encrypted
    int reminder_sent
    int version
    text deadline_at
  }
  messages {
    text id PK
    text conversation_id FK
    text sender
    text masked_text
    text dedupe_key UK
  }
  pii_vault {
    text awb PK
    text token PK
    blob value_encrypted
  }
  tms_operations {
    text id PK
    text idempotency_key UK
    text awb FK
    text lane
    text action
    text fingerprint
    int sequence
    blob payload_encrypted
    text state
    int sends
    real lease_until
  }
  shipment_events {
    text event_id PK
    text awb FK
    text at
    text actor
    text event_type
    text metadata_masked
    text conversation_id
    text operation_id
  }
  llm_usage {
    text id PK
    text conversation_id FK
    int tokens_in
    int tokens_out
    real cost_inr
  }
```

| Table | Holds |
|---|---|
| `tms_tenants` | One TMS account for each API key, encrypted |
| `shipments`, `ingested_ndrs` | Failed deliveries read from the TMS, and which failure reports were already seen |
| `conversations`, `messages` | State, language, owner and deadlines; messages with personal data masked |
| `pii_vault` | Names, phones, addresses and original messages, encrypted |
| `opt_outs` | Who wrote STOP, by a keyed hash of the phone |
| `tms_operations` | The write journal that prevents duplicate bookings |
| `shipment_events` | The timeline of each parcel |
| `voice_calls`, `voice_notes` | At most one fallback call for each chat; which messages were spoken |
| `phone_contacts`, `phone_inbox`, `phone_outbox` | Which phone is in which chat, and messages waiting to be handled or sent |
| `llm_usage` | Tokens and cost of each LLM answer |

- `shipment_events` is append-only. Database triggers reject `UPDATE` and `DELETE`.
- A partial unique index allows only one unresolved operation (`PENDING`, `IN_PROGRESS`, `UNKNOWN`, `ESCALATED`) per shipment and lane, so concurrent requests cannot both book.
- State change, message and event are committed in one transaction. No transaction stays open during a network call.
- `conversations.version` detects conflicting updates; an in-process lock per conversation keeps message order.

## 6a. Operations console and human takeover

- **One writer at a time.** A conversation has at most one owner. Taking over waits for any reply or TMS write already under way, discards the plan that awaited a yes, and pauses the agent. Every operator route checks ownership in the backend. STOP still works, and it removes the owner.
- **Safe resume.** The chat cannot go back to the agent, or be closed, while a TMS write is unresolved. A booking made by the operator is known to the agent afterwards.
- **Operator writes** use the same journal, brand rules and duplicate protection as the agent.
- **Save these first** adds fixed points: up to 40 for the order value, 30 for a repeated failure, 30 for how easily a chat can fix the reason. The desk shows the sum and its parts. *Contact next 5* uses the same order.
- **Statuses** are read from the TMS journal, not from the chat. *Rescued* means a re-attempt that the TMS confirmed or RESQ reconciled, without a later return.
- **Silence.** A reply is awaited for `reminder_after_minutes`. Then one reminder is sent, `reminder_sent` is stored with it in one transaction, and a second is never possible. After `handoff_after_minutes` more, a person takes over. No reminder follows a booking, return, STOP, handoff or takeover. Reminders and calls wait outside 9:00 to 21:00 IST.
- **Voice fallback** is off by default. It needs `RESQ_VOICE_ENABLED` and the brand's `voice_fallback`, and comes only after the reminder and its wait. A call is stored before dialling and never repeated. The simulator marks every record `simulated`. Twilio webhooks must carry a valid signature.
- **Personal data** is masked on screen until an operator asks for it, and the timeline records who did.
- **Access.** Without `RESQ_CONSOLE_PASSWORD`, the console answers only requests from the same machine. With it, sign-in sets an HttpOnly, SameSite=Strict cookie. All operators share one password; the name they type is not verified.

## 7. Failure recovery

| Failure | Response | Customer sees |
|---|---|---|
| Read returns 500 (5 of about 60 in our tests) | Retry with backoff | Nothing |
| 429 | Wait for `Retry-After` | A slower reply |
| Write response lost | Reconcile (section 5) | Confirmation only once verified |
| Still unclear | `ESCALATED`, human handoff | "Our team will confirm this shortly" |
| LLM failure or invalid output | Rule-based parser, else ask again | A normal question |
| Pincode lookup unavailable | Result `UNKNOWN`, human review | "Our team will check this" |
| Process crash | Resume from the journal and saved states | At most a delay |
| Repeated message | Return the stored reply. The evaluation contract has no message id, so identical text counts as a repeat only if it was sent before the previous reply existed | Same reply |
| Webhook dropped | Polling finds the NDR | Nothing |

## 8. Security boundaries

```mermaid
flowchart LR
  subgraph U["Untrusted"]
    C["Customer text"]
    L["LLM output"]
  end
  subgraph T["Trusted application"]
    G["Mask and validate"]
    R["Rules and brand permissions"]
    V[("Encrypted vault")]
  end
  subgraph X["External"]
    P["LLM provider"]
    M["Dellivery TMS"]
  end
  C --> G
  G -->|tokens only| P
  P --> L
  L -->|strict JSON| R
  V -->|only for approved writes and final messages| R
  R --> M
```

- Personal data is held only in `pii_vault`, encrypted with a key from the environment. Stored messages, events, logs and prompts use tokens such as `[PHONE]`. The original of each customer message is kept in the vault for operators.
- The LLM has no tools and no TMS access. It can propose an intent, never an action outside the brand's permissions.
- Every outgoing message is checked for refunds, discounts, coupons, compensation and guarantees. A failed check is replaced with approved wording.
- An opt-out also applies to the customer's other shipments under the same TMS key, matched on a keyed hash of the phone number. The evaluation route skips this match, because sandbox test shipments share one phone number.
- API keys sent to the evaluation endpoint are encrypted at rest and never logged.
- The operations console requires a login when deployed. Evaluation routes exist only when `ENABLE_EVAL_HOOKS=true`.

## 9. Deployment

One RESQ container behind Caddy, which handles HTTPS, on one AWS instance (Lightsail or EC2) with a persistent volume for SQLite. Hosts with temporary disks are unsuitable, because losing the journal would remove the duplicate-booking protection.

The rate limiter and the conversation locks are **local to one process**. RESQ takes a file lock at startup and refuses a second process on the same database (Linux and macOS; Windows has no such lock). Two servers with separate databases are not protected from each other. Steps, backups and what has been checked: [deployment.md](docs/deployment.md).

## 10. Trade-offs

| Choice | Why | What it costs |
|---|---|---|
| SQLite and one process | The rate limit, locks and jobs are simple to get right and to prove. At 25 requests a minute, the TMS key is the bottleneck, not the server | No second server and no failover. Growing needs PostgreSQL or Redis for the limiter and locks |
| Read the TMS several times before resending a lost write | One booking, even when the TMS loses its reply | The customer waits some seconds, and each check uses the request allowance |
| Stop and ask a person when a write stays unclear | A wrong "it is booked" is worse than a delay | More work for the desk in bad hours |
| Rules decide, the LLM only reads | Testable, works when the LLM is down, and a customer cannot talk it into an action | Wording that neither understands is asked again |
| Rules and LLM must both see the yes | A misreading cannot book or return a parcel | An unusual yes is sometimes asked twice |
| Every reply is a prepared text | No invented promises, and each language can be reviewed | Replies sound less personal |
| Masked text goes to the LLM, addresses never | Personal data stays inside | Addresses are read by rules only, which miss unusual ones |
| Voice notes go to Gemini unmasked | A recording cannot be masked | Off by default, for made-up customers only, and a spoken yes does not count |
| Gemini 3.5 Flash-Lite on a free key | No cost, and it understood 158 of 160 test messages | 24 of 160 answers came after the 6 second limit, when the rules answer alone. The free key has a daily limit |
| A changed date after a booking goes to a person | The TMS has no cancel call and would hold two bookings | Not automatic |
| Polling instead of TMS webhooks | The TMS team says webhooks drop events | New failures appear up to two minutes late |
| One shared desk password | Enough for a demonstration | Operators are not told apart reliably. A real rollout needs Dellivery's login |
| "Save these first" uses fixed points | Easy to explain and to change | A judgement, not a prediction. The pilot data has no delivery outcomes to learn from |
| A plain HTML console | No build step, one file to serve | Harder to extend than a component framework |
| Telegram asked by polling, not by webhook | No address to open or protect, and one setting to connect it | One request always open, and one program for each bot |
