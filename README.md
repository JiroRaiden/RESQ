# RESQ

Recovery and Engagement System for Quick Delivery. *Every failed delivery deserves another chance.*

RESQ contacts customers after a failed cash-on-delivery attempt, agrees the next step in their language, and records it in the Dellivery TMS without ever booking twice.

**Current state:** the TMS core, conversation agent and evaluation endpoints are built and tested. The operations console, customer simulator and human takeover work too. Deployment is still to come. See [implementation status](docs/implementation-status.md).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -m "not live"
uvicorn app.main:app   # console at http://localhost:8000
```

| Path | Contents |
|---|---|
| `app/main.py` | Web application and evaluation endpoints |
| `app/agent.py` | Conversation states, confirmation, actions, handoff |
| `app/nlu.py`, `app/text.py`, `app/llm.py` | Understanding: rules first, optional LLM |
| `app/replies.py` | Every customer message, in four languages |
| `app/console.py`, `app/board.py`, `app/static/index.html` | Operations console, simulator and metrics |
| `app/voice_fallback.py` | Optional voice call, simulated unless configured |
| `app/safety.py`, `app/pincode.py` | Masking, promise check, address checks |
| `app/tms_client.py` | All TMS traffic: limiter, retries, pagination, cache |
| `app/operations.py` | Duplicate-safe writes: journal, reconciliation, escalation |
| `app/ingest.py` | Copies open NDRs into RESQ |
| `app/db.py` | SQLite schema and append-only timeline |
| `app/tenants.py`, `app/crypto.py`, `app/config.py` | Per-key clients, encryption, settings and brand rules |
| `eval/` | Evaluation script, unseen conversations and results |
| `docs/` | Discovery, architecture, testing, status |

![The operations console](docs/images/desk.png)

Settings are listed in [.env.example](.env.example).
