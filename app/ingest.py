"""Copies open NDRs from the TMS into RESQ.

The TMS lists open NDRs oldest first, so new ones appear on the last page, and
closing one moves every later row forward. Reading pages forwards could therefore
skip rows. RESQ reads backwards from the last page: rows can then only move onto
pages it has yet to read.
"""

import json
import logging
import math

from app.crypto import Cipher
from app.db import Database, add_event, utcnow
from app.tenants import TMSGateway
from app.tms_client import MAX_PAGE_SIZE

log = logging.getLogger("resq.ingest")


class Ingestor:
    def __init__(self, db: Database, cipher: Cipher, gateway: TMSGateway):
        self._db, self._cipher, self._gateway = db, cipher, gateway

    async def poll(self, tenant_id: str, *, full: bool = False) -> int:
        """Return how many new NDRs were stored.

        Stops at the first page without news, unless a complete scan is requested
        or has never finished for this tenant.
        """
        client = self._gateway.client(tenant_id)
        row = self._db.one("SELECT last_full_scan_at FROM tms_tenants WHERE id=?", (tenant_id,))
        full = full or row["last_full_scan_at"] is None
        # Any page reports the total, which gives the last page.
        body = await client.list_ndrs(1)
        page = max(1, math.ceil(int(body.get("total") or 0) / MAX_PAGE_SIZE))
        if page > 1:
            body = await client.list_ndrs(page)
        stored = 0
        while True:
            fresh = self.store_many(tenant_id, body["data"])
            stored += fresh
            # An empty page only means that rows closed since the total was read.
            if page == 1 or (not full and body["data"] and fresh == 0):
                break
            page -= 1
            body = await client.list_ndrs(page)
        if full:
            with self._db.transaction() as tx:
                tx.execute("UPDATE tms_tenants SET last_full_scan_at=? WHERE id=?",
                           (utcnow(), tenant_id))
        return stored

    def store_many(self, tenant_id: str, rows: list[dict]) -> int:
        stored = 0
        with self._db.transaction() as tx:
            for row in rows:
                try:
                    stored += self._store(tx, tenant_id, row)
                except (KeyError, TypeError, AttributeError) as exc:
                    log.error("skipped malformed ndr error=%s", type(exc).__name__)
        return stored

    def _store(self, tx, tenant_id: str, ndr: dict) -> bool:
        customer, address = ndr["customer"], ndr["address"]
        awb, ndr_id = ndr["awb"], ndr["ndr_id"]
        values = (tenant_id, awb, ndr_id, ndr["brand"], ndr["reason_code"],
                  ndr.get("courier_remark"), ndr.get("attempt_no"), ndr.get("attempted_at"),
                  ndr.get("payment_mode"), ndr.get("cod_amount"),
                  customer.get("preferred_language"), address.get("city"),
                  json.dumps(ndr.get("items") or [], ensure_ascii=False), utcnow())
        secrets = {"[CUSTOMER_NAME]": customer["name"], "[PHONE]": customer["phone"],
                   "[ADDRESS]": {k: address.get(k)
                                 for k in ("line1", "landmark", "city", "pincode")}}
        if None in (awb, ndr_id, ndr["brand"], ndr["reason_code"]):
            raise KeyError("required field is null")
        if tx.execute("SELECT 1 FROM ingested_ndrs WHERE tenant_id=? AND ndr_id=?",
                      (tenant_id, ndr_id)).fetchone():
            return False
        tx.execute(
            "INSERT INTO shipments (tenant_id, awb, ndr_id, brand, reason_code, courier_remark,"
            " attempt_no, attempted_at, payment_mode, cod_amount, preferred_language, city,"
            " items_json, ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (tenant_id, awb) DO UPDATE SET ndr_id=excluded.ndr_id,"
            " reason_code=excluded.reason_code, courier_remark=excluded.courier_remark,"
            " attempt_no=excluded.attempt_no, attempted_at=excluded.attempted_at,"
            " payment_mode=excluded.payment_mode, city=excluded.city,"
            " ingested_at=excluded.ingested_at", values)
        tx.execute("INSERT INTO ingested_ndrs (tenant_id, ndr_id, awb) VALUES (?,?,?)",
                   (tenant_id, ndr_id, awb))
        for token, value in secrets.items():
            tx.execute("INSERT INTO pii_vault (tenant_id, awb, token, value_enc) VALUES (?,?,?,?)"
                       " ON CONFLICT DO UPDATE SET value_enc=excluded.value_enc",
                       (tenant_id, awb, token, self._cipher.seal(value)))
        add_event(tx, tenant_id, awb, "NDR_INGESTED", ndr_id=ndr_id, brand=ndr["brand"],
                  reason_code=ndr["reason_code"])
        return True
