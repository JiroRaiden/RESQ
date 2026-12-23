# RESQ

Recovery and Engagement System for Quick Delivery. *Every failed delivery deserves another chance.*

RESQ contacts customers after a failed cash-on-delivery attempt, agrees the next step in their language, and records it in the Dellivery TMS without ever booking twice.

**Current state:** the TMS core is built and tested. There is no web application to run yet. See [implementation status](docs/implementation-status.md).

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -m "not live"
```

| Path | Contents |
|---|---|
| `app/tms_client.py` | All TMS traffic: limiter, retries, pagination, cache |
| `app/operations.py` | Duplicate-safe writes: journal, reconciliation, escalation |
| `app/ingest.py` | Copies open NDRs into RESQ |
| `app/db.py` | SQLite schema and append-only timeline |
| `app/tenants.py`, `app/crypto.py`, `app/config.py` | Per-key clients, encryption, settings |
| `docs/` | Discovery, architecture, testing, status |

Settings are listed in [.env.example](.env.example).
