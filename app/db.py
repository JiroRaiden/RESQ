"""SQLite storage: schema, transactions and the append-only shipment timeline."""

import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS tms_tenants (
    id TEXT PRIMARY KEY,
    api_key_enc BLOB NOT NULL,
    created_at TEXT NOT NULL,
    last_full_scan_at TEXT,
    desk INTEGER NOT NULL DEFAULT 0  -- the account that the operations console uses
);
CREATE TABLE IF NOT EXISTS shipments (
    tenant_id TEXT NOT NULL REFERENCES tms_tenants(id),
    awb TEXT NOT NULL,
    ndr_id TEXT NOT NULL,
    brand TEXT NOT NULL,
    reason_code TEXT NOT NULL,
    courier_remark TEXT,
    attempt_no INTEGER,
    attempted_at TEXT,
    payment_mode TEXT,
    cod_amount INTEGER,
    preferred_language TEXT,
    city TEXT,
    items_json TEXT NOT NULL DEFAULT '[]',
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, awb)
);
CREATE INDEX IF NOT EXISTS ix_shipments_filter ON shipments(tenant_id, reason_code, brand);
CREATE TABLE IF NOT EXISTS ingested_ndrs (
    tenant_id TEXT NOT NULL,
    ndr_id TEXT NOT NULL,
    awb TEXT NOT NULL,
    PRIMARY KEY (tenant_id, ndr_id),
    FOREIGN KEY (tenant_id, awb) REFERENCES shipments(tenant_id, awb)
);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    awb TEXT NOT NULL,
    state TEXT NOT NULL,
    language TEXT,
    owner TEXT,
    slots_enc BLOB,
    reminder_sent INTEGER NOT NULL DEFAULT 0 CHECK (reminder_sent IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 0,
    deadline_at TEXT,  -- when to remind, call or hand off if the customer stays silent
    honour_opt_out INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (tenant_id, awb) REFERENCES shipments(tenant_id, awb)
);
CREATE INDEX IF NOT EXISTS ix_conversations_awb ON conversations(tenant_id, awb);
CREATE INDEX IF NOT EXISTS ix_conversations_deadline ON conversations(deadline_at) WHERE deadline_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    sender TEXT NOT NULL,
    masked_text TEXT NOT NULL,  -- the original is in pii_vault as "message:<id>"
    reply_to TEXT REFERENCES messages(id),
    dedupe_key TEXT UNIQUE,
    at REAL NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_messages_conversation ON messages(conversation_id, created_at);
CREATE TABLE IF NOT EXISTS pii_vault (
    tenant_id TEXT NOT NULL,
    awb TEXT NOT NULL,
    token TEXT NOT NULL,
    value_enc BLOB NOT NULL,
    PRIMARY KEY (tenant_id, awb, token),
    FOREIGN KEY (tenant_id, awb) REFERENCES shipments(tenant_id, awb)
);
CREATE TABLE IF NOT EXISTS opt_outs (
    tenant_id TEXT NOT NULL REFERENCES tms_tenants(id),
    phone_tag TEXT NOT NULL,  -- keyed hash, not the number
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, phone_tag)
);
CREATE TABLE IF NOT EXISTS tms_operations (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tms_tenants(id),
    awb TEXT NOT NULL,
    lane TEXT NOT NULL CHECK (lane IN ('shipment', 'opt_out')),
    action TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    payload_enc BLOB NOT NULL,
    state TEXT NOT NULL CHECK (state IN
        ('PENDING', 'IN_PROGRESS', 'UNKNOWN', 'SUCCEEDED', 'FAILED', 'RECONCILED', 'ESCALATED')),
    code TEXT,
    sends INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    conversation_id TEXT REFERENCES conversations(id),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (tenant_id, fingerprint, sequence)
);
-- Database-level duplicate protection: one unresolved write per shipment.
-- ESCALATED counts as unresolved until a person settles it. Opt-out has its own
-- lane so that an unclear booking can never delay a STOP.
CREATE UNIQUE INDEX IF NOT EXISTS ux_operations_unresolved
    ON tms_operations(tenant_id, awb, lane)
    WHERE state IN ('PENDING', 'IN_PROGRESS', 'UNKNOWN', 'ESCALATED');
CREATE INDEX IF NOT EXISTS ix_operations_awb ON tms_operations(tenant_id, awb);
-- One call per conversation, recorded before dialling so that a crash cannot ring twice.
CREATE TABLE IF NOT EXISTS voice_calls (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL UNIQUE REFERENCES conversations(id),
    provider TEXT NOT NULL,
    simulated INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('REQUESTED', 'PLACED', 'SIMULATED', 'FAILED', 'UNKNOWN')),
    provider_ref TEXT,
    digit TEXT,
    created_at TEXT NOT NULL
);
-- Chats on real phones. The number is encrypted. `contact` is the channel and a keyed hash, such as "telegram:1a2b".
CREATE TABLE IF NOT EXISTS phone_contacts (
    contact TEXT PRIMARY KEY,
    address_enc BLOB NOT NULL,
    conversation_id TEXT REFERENCES conversations(id),  -- the chat this phone is in now
    last_inbound_at REAL NOT NULL  -- WhatsApp allows free text for 24 hours after this
);
CREATE INDEX IF NOT EXISTS ix_phone_contacts_conversation ON phone_contacts(conversation_id);
-- Stored before the provider gets its answer, so that a restart loses nothing.
CREATE TABLE IF NOT EXISTS phone_inbox (
    id TEXT PRIMARY KEY,  -- from the provider: a repeated delivery is ignored
    contact TEXT NOT NULL,
    payload_enc BLOB,  -- removed once handled
    state TEXT NOT NULL CHECK (state IN ('NEW', 'DONE', 'STARTED', 'IGNORED', 'FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL,
    received_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_phone_inbox_new ON phone_inbox(next_at) WHERE state='NEW';
-- Written in the same transaction as the message itself.
CREATE TABLE IF NOT EXISTS phone_outbox (
    message_id TEXT PRIMARY KEY REFERENCES messages(id),
    conversation_id TEXT NOT NULL REFERENCES conversations(id),
    state TEXT NOT NULL DEFAULT 'PENDING' CHECK (state IN
        ('PENDING', 'SENDING', 'SENT', 'DELIVERED', 'READ', 'FAILED', 'UNKNOWN')),
    provider_id TEXT,
    code TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_phone_outbox_pending ON phone_outbox(conversation_id) WHERE state='PENDING';
CREATE INDEX IF NOT EXISTS ix_phone_outbox_provider ON phone_outbox(provider_id);
-- Messages that were spoken. The recording itself is never stored.
CREATE TABLE IF NOT EXISTS voice_notes (
    message_id TEXT PRIMARY KEY REFERENCES messages(id)
);
CREATE TABLE IF NOT EXISTS shipment_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    tenant_id TEXT NOT NULL,
    awb TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    metadata_masked TEXT NOT NULL,
    conversation_id TEXT,
    operation_id TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_awb ON shipment_events(tenant_id, awb, seq);
CREATE TRIGGER IF NOT EXISTS shipment_events_no_update BEFORE UPDATE ON shipment_events
    BEGIN SELECT RAISE(ABORT, 'shipment_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS shipment_events_no_delete BEFORE DELETE ON shipment_events
    BEGIN SELECT RAISE(ABORT, 'shipment_events is append-only'); END;
CREATE TABLE IF NOT EXISTS llm_usage (
    id TEXT PRIMARY KEY,
    conversation_id TEXT REFERENCES conversations(id),
    model TEXT NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    cost_inr REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""

EVENT_TYPES = frozenset({
    # Required by the brief.
    "NDR_INGESTED", "OUTREACH_SENT", "REMINDER_SENT", "PII_MASKED", "PINCODE_CHECKED",
    "OUTCOME_CAPTURED", "TMS_WRITE_ATTEMPT", "TMS_WRITE_RECONCILED", "TMS_WRITE_CONFIRMED",
    "OPTED_OUT", "HUMAN_TAKEOVER", "VOICE_FALLBACK_TRIGGERED", "CLOSED_POLITE_REFUSAL",
    "CLOSED_ABUSE",
    # Additional: unsuccessful or unclear writes must also be visible.
    "TMS_WRITE_UNKNOWN", "TMS_WRITE_FAILED", "TMS_WRITE_ESCALATED", "TMS_WRITE_BLOCKED",
    "TMS_WRITE_RESOLVED",
    # Automation asked for a person. HUMAN_TAKEOVER is recorded when one takes the chat.
    "NEEDS_HUMAN", "AUTOMATION_RESUMED", "OPERATOR_CLOSED", "PERSONAL_DATA_VIEWED", "VOICE_ANSWERED",
    "VOICE_NOTE_READ", "VOICE_NOTE_UNCLEAR", "CHAT_REPLACED",
})

# Only these keys may appear in event metadata. Names, phones and addresses have
# no key here, so they cannot be logged by mistake.
EVENT_KEYS = frozenset({
    "ndr_id", "reason_code", "brand", "language", "action", "date", "slot", "code", "state",
    "send", "reads", "reference", "outcome", "tokens", "pincode_status", "serviceable",
    "cod_eligibility", "recognised_city", "simulated", "provider", "via", "digit",
})
_PII_SHAPES = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)|[^\s@]+@[^\s@]+\.\w+")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Database:
    """One connection per thread. Writes use short BEGIN IMMEDIATE transactions."""

    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._guard = threading.Lock()
        self.connection.executescript(SCHEMA)

    @property
    def connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10, isolation_level=None,
                                   check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            # The write journal must survive power loss, not just a process crash.
            conn.execute("PRAGMA synchronous=FULL")
            self._local.conn = conn
            with self._guard:
                self._connections.append(conn)
        return conn

    @contextmanager
    def transaction(self):
        """Never await inside this block: it would hold the write lock during I/O."""
        conn = self.connection
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")

    def one(self, sql: str, params=()) -> sqlite3.Row | None:
        return self.connection.execute(sql, params).fetchone()

    def all(self, sql: str, params=()) -> list[sqlite3.Row]:
        return self.connection.execute(sql, params).fetchall()

    def close(self) -> None:
        with self._guard:
            for conn in self._connections:
                conn.close()
            self._connections.clear()
        self._local = threading.local()


def add_event(conn, tenant_id: str, awb: str, event_type: str, *, actor: str = "system",
              conversation_id: str | None = None, operation_id: str | None = None,
              **metadata) -> str:
    """Append one timeline event inside the caller's transaction."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {event_type}")
    unknown = metadata.keys() - EVENT_KEYS
    if unknown:
        raise ValueError(f"event metadata keys not allowed: {sorted(unknown)}")
    metadata = {
        key: _PII_SHAPES.sub("[REDACTED]", value) if isinstance(value, str) else value
        for key, value in metadata.items() if value is not None
    }
    event_id = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO shipment_events (event_id, tenant_id, awb, at, actor, event_type,"
        " metadata_masked, conversation_id, operation_id) VALUES (?,?,?,?,?,?,?,?,?)",
        (event_id, tenant_id, awb, utcnow(), actor, event_type,
         json.dumps(metadata, ensure_ascii=False), conversation_id, operation_id),
    )
    return event_id


def timeline(db: Database, tenant_id: str, awb: str) -> list[dict]:
    rows = db.all("SELECT * FROM shipment_events WHERE tenant_id=? AND awb=? ORDER BY seq",
                  (tenant_id, awb))
    return [{**dict(row), "metadata_masked": json.loads(row["metadata_masked"])} for row in rows]
