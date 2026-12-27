# RESQ

**Recovery and Engagement System for Quick Delivery.** *Every failed delivery deserves another chance.*

When a cash-on-delivery parcel cannot be delivered, RESQ chats with the customer in English, Hindi, Hinglish or Tamil, agrees the next step, and records it in the Dellivery TMS. The TMS sometimes loses the reply to a write it has already processed; RESQ still books only once.

**Live:** <https://13-126-32-252.sslip.io>. It stays up until at least 31 January 2027.

## Test login

| Where | Name | Password |
|---|---|---|
| Operations console, <https://13-126-32-252.sslip.io> | any name | `resq-judges-2026` |
| Evaluation endpoints | none | none; send a TMS sandbox key |

This password is public on purpose. The site holds only sandbox parcels and made-up customers, everyone shares it, and other visitors can see what you type. **Please do not enter real names, phones or addresses.**

![The operations console](docs/images/desk.png)

## Quick start

Python 3.13 was used for all tests.

```bash
python3 -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
uvicorn app.main:app
```

Open <http://localhost:8000> and enter your name. There is no password on your own machine. No keys are needed: on first use RESQ creates its own free TMS sandbox account.

## Try it in five minutes

1. In the console, open the customer simulator and create a customer with the reason *not reachable* and the language Hinglish.
2. Reply as the customer: `kal shaam 5 baje bhej dena`. RESQ reads the calendar date back and asks for a yes. Nothing is booked yet. If tomorrow is a Sunday, it explains that and asks for another day.
3. Reply `haan sahi hai`. The booking appears in the timeline on the right as *Sent to delivery system*, then *Delivery system confirmed*.
4. Create an address problem in Tamil and send an address with pincode `000000`. RESQ refuses it and asks again.
5. Take over a chat with one click. The agent goes silent until you hand it back.
6. Reply `STOP` as any customer. One polite confirmation follows, and nothing after it.

## What it does

| Area | Behaviour |
|---|---|
| Conversation | One pass extracts date, time, address, landmark, pincode and prepaid intent. It repeats the plan and waits for a yes |
| Write-back | Re-attempt, address, prepaid link, return and opt-out, each verified in the TMS before the customer is told |
| Duplicate protection | Durable journal, a fingerprint for each request, reads before any resend, and a person when the result stays unclear |
| Rules in code | Brand permissions, date limits and pincode checks. The LLM can suggest a meaning, never an action |
| Safety | STOP handled first, personal data masked and encrypted, promises of money blocked, abuse closed politely |
| Operations console | Queue, filters, metrics, chat, timeline, one-click takeover, manual replies and bookings |
| Save these first | Ranks open parcels by order value, repeated failure and reason, and says why. Fixed points, not a prediction |
| WhatsApp | Chats through Meta's Cloud API. Built but not live, see below: [how to connect it](docs/whatsapp.md) |
| Voice notes | Gemini writes down English, Hindi and Tamil. A typed yes is still needed before a booking. Off by default |
| Silence | One reminder, then a person. An optional voice call can come between them; it is off by default |

## Feature status

| Feature | Status |
|---|---|
| Chat in English, Hindi, Hinglish and Tamil | **Works.** Hindi and Tamil wording has not been reviewed by a native speaker |
| Booking, address change, prepaid link, return, opt-out in the TMS | **Works**, tested against the live sandbox |
| No duplicate booking when the TMS loses its reply | **Works**, tested against the live sandbox |
| Console, timeline, takeover, customer simulator, reminder | **Works** |
| Evaluation endpoints | **Work**, on the live site too |
| Gemini reading messages | **Works** on the live site, on a free key. If it is late or over its limit, the rules answer alone |
| Voice notes | **Work** on the live site in the simulator: a Hindi one was read correctly. Tamil accuracy has not been measured |
| Save these first | **Works.** Fixed points, not a prediction |
| WhatsApp | **Built, not live.** Tested against simulated Meta requests only. Meta requires business verification before the number can chat |
| Voice call after silence | **Simulated.** Twilio and Exotel requests are built, but no real call was placed |
| Automatic change of a confirmed booking | **Not built.** It goes to a person, because the TMS has no cancel call |
| Separate operator accounts, several servers | **Not built** |

More detail: [implementation status](docs/implementation-status.md).

## AI usage log

RESQ was built with Claude, Anthropic's AI, working under Bishal's direction from 23 to 27 December 2026.

| Work | Who |
|---|---|
| Product brief, order of work and priorities | Bishal wrote the brief, with every required feature, and approved the design before coding began |
| Inspection of the pilot pack and the TMS, design proposals | Claude |
| Code, tests and documents | Claude wrote them |
| Extra test conversations and the 160 messages for comparing LLMs | Claude wrote them, so they are not real customer messages |
| Business decisions | Bishal: a confirmed "never ordered" becomes a return while doubt goes to a person; the voice call stays off by default; COD eligibility stays unknown without proof; Gemini on a free key; the AI reads almost every message; which bonus features to add |
| Automated tests and checks against the sandbox | Claude ran them. Results are in [testing](docs/testing.md) |
| AWS server, installation, keys, LLM comparison run | Bishal, following steps from Claude |
| Trying the live site | Bishal: bookings in chat, voice notes, the deployment check, and the WhatsApp attempt with Meta |

**AI inside the product.** Gemini 3.5 Flash-Lite reads masked customer messages and writes down voice notes. It never writes to customers and cannot start an action: rules check its reading, and the customer has to confirm. How it was chosen: [LLM comparison](docs/llm-comparison.md).

Commits carry only Bishal's name; this log records the AI's share.

## Architecture

```mermaid
flowchart LR
  TMS[("Dellivery TMS")] --> ING["Ingestion"] --> AG["Agent<br/>state machine"]
  CH["Customer chat"] --> SAFE["STOP and masking"] --> NLU["Understanding<br/>rules, optional LLM"] --> AG
  AG --> RULES["Business and brand rules"] --> OPS["Write journal<br/>and reconciliation"] --> TMS
  DESK["Operations console"] --> AG
```

One Python process and one SQLite file. **Run one instance only.** The TMS limit of 25 requests a minute is enforced inside the process, so RESQ refuses to start a second process on the same database file (on Linux and macOS). Diagrams, data model and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

**Stack:** Python, FastAPI, Pydantic, httpx, SQLite in WAL mode, plain HTML and JavaScript without a build step, Docker, Caddy.

| Path | Contents |
|---|---|
| `app/main.py` | Web application, evaluation endpoints, background jobs |
| `app/agent.py` | Conversation states, confirmation, handoff |
| `app/nlu.py`, `app/text.py` | Understanding by rules |
| `app/llm.py`, `app/llm_providers.py` | Optional LLM: Gemini, Anthropic or an OpenAI-compatible host |
| `app/replies.py` | Every customer message, in four languages |
| `app/tms_client.py` | All TMS traffic: limiter, retries, pagination, cache |
| `app/operations.py` | Duplicate-safe writes: journal, reconciliation, escalation |
| `app/safety.py`, `app/pincode.py`, `app/crypto.py` | Masking, promise check, address checks, encryption |
| `app/console.py`, `app/board.py`, `app/static/index.html` | Operations console, simulator and metrics |
| `app/ingest.py`, `app/tenants.py`, `app/db.py`, `app/config.py` | Polling, TMS accounts, schema and timeline, settings and brand rules |
| `app/voice_fallback.py` | Optional voice call, simulated unless configured |
| `app/whatsapp.py` | Meta's webhook, inbox, outbox and voice note download |
| `eval/`, `tests/`, `deploy/` | Evaluation, tests, hosting |

## Settings

All settings are optional for local use. Copy [.env.example](.env.example) to `.env` to change them; it explains each one. The most important:

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_EVAL_HOOKS` | `false` | Adds the evaluation endpoints |
| `RESQ_CONSOLE_PASSWORD` | empty | Required to use the console from another machine, **including through Docker** |
| `RESQ_SECRET_KEY` | empty | Encrypts personal data. When empty, a key file is created beside the database |
| `RESQ_DB_PATH` | `resq.db` | Must be on a disk that survives restarts |
| `RESQ_TMS_API_KEY` | empty | Your TMS account. Also turns on polling for new failed deliveries |
| `RESQ_LLM_PROVIDER`, `_MODEL`, `_API_KEY` | no model | `gemini`, `anthropic` or `openai-compatible` (which also needs `_BASE_URL`). Without a model and key RESQ uses rules only |
| `RESQ_BRANDS_FILE` | empty | JSON list of brand rules. The pilot pack supplies none, so its ten brands allow every action |

## Docker

```bash
docker build -t resq .
docker run -d --name resq -p 127.0.0.1:8000:8000 -v resq-data:/data \
  -e RESQ_CONSOLE_PASSWORD=choose-one -e ENABLE_EVAL_HOOKS=true resq
```

Then open <http://localhost:8000> in Chrome or Firefox and sign in with that password. The database lives in the `resq-data` volume.

## Deployment

RESQ runs on one AWS Lightsail server in Mumbai. To set up another:

On an Ubuntu server with ports 80 and 443 open: `sudo deploy/setup.sh your.domain`. It starts RESQ behind HTTPS and generates the passwords. Steps for AWS, backups and updates: [deployment guide](docs/deployment.md).

## Evaluation endpoints

Available only with `ENABLE_EVAL_HOOKS=true`.

```bash
curl -X POST http://localhost:8000/api/eval/conversations -H 'Content-Type: application/json' \
  -d '{"awb": "SHIPMENT_ID", "tms_api_key": "API_KEY"}'
# {"conversation_id": "…", "messages": [{"text": "…"}]}

curl -X POST http://localhost:8000/api/eval/conversations/CONVERSATION_ID/messages \
  -H 'Content-Type: application/json' -d '{"text": "kal shaam ko bhej do"}'
# {"messages": [{"text": "…"}]}
```

The second call answers only after any TMS write has been confirmed, reconciled or handed to a person. Any valid TMS key works, and each key has its own request limit.

## Testing

```bash
pytest -n 4 -m "not live"          # offline, about 20 seconds
RESQ_LIVE_TMS=1 pytest -n 4 -m live   # real sandbox, about 90 seconds
python -m eval.run_eval            # 300 pilot conversations
python -m eval.compare_llms        # measure LLM providers; needs their keys. Free Gemini key: add --free-tier
python3 deploy/check.py https://your.domain   # a running deployment, against the real TMS
```

On wording RESQ had not seen, 157 of 181 conversations (87%) ended correctly at the first attempt, and the hardest set scored 78%. How these were measured, and why the 300 pilot conversations are not an accuracy score: [evaluation](docs/evaluation.md). Test results: [testing](docs/testing.md).

## Documents

[Discovery](docs/discovery.md) · [Architecture](ARCHITECTURE.md) · [Assessment of the pilot pack and TMS](docs/assessment.md) · [Evaluation](docs/evaluation.md) · [Choosing an LLM](docs/llm-comparison.md) · [Testing](docs/testing.md) · [Deployment](docs/deployment.md) · [Walkthrough notes](docs/walkthrough_notes.md) · [Implementation status](docs/implementation-status.md)
