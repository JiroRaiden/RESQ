"""In-memory TMS that behaves as the real sandbox did on 23 Dec 2026.

tests/test_tms_contract.py runs the same checks against this fake and, on request,
against the live sandbox, so that the two cannot drift apart unnoticed.
"""

import asyncio
import copy
import json
import re
import uuid
from collections import Counter, deque
from datetime import date, datetime, timedelta, timezone

import httpx


class FakeTMS(httpx.AsyncBaseTransport):
    def __init__(self, today: date, ndr_count: int = 3, *, honour_keys: bool = True,
                 rate_limit: int | None = None):
        self.today = today
        self.honour_keys = honour_keys
        self.rate_limit = rate_limit
        self.ndrs: list[dict] = []
        self.shipments: dict[str, dict] = {}
        self.replies: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.keys: list[str] = []
        # Faults are consumed one per request: see _write and _read.
        self.write_faults: deque[str] = deque()
        self.read_faults: deque[str] = deque()
        self.stale_reads = 0
        self._stale: dict[str, dict] = {}
        self.latency = 0.0
        for index in range(ndr_count):
            self.add_ndr("CUSTOMER_NOT_REACHABLE", awb=f"DLVTEST{index:06d}")

    def add_ndr(self, reason="CUSTOMER_NOT_REACHABLE", language=None, name="Asha Verma",
                awb=None, city="Mumbai", pincode="400013", remark=None, brand="Wakefit") -> str:
        awb = awb or f"DLVS{uuid.uuid4().hex[:8].upper()}"
        at = datetime.now(timezone.utc).isoformat()
        address = {"line1": "108, Civil Lines", "city": city, "pincode": pincode}
        self.ndrs.append({
            "ndr_id": f"NDR{len(self.ndrs):06d}{awb[-4:]}", "awb": awb, "brand": brand,
            "reason_code": reason, "courier_remark": remark or "Phone switched off, no answer at door",
            "attempt_no": 2, "attempted_at": at, "payment_mode": "COD", "cod_amount": 399,
            "customer": {"name": name, "phone": "9167021521", "preferred_language": language},
            "address": address, "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}]})
        self.shipments[awb] = {
            "awb": awb, "brand": "Wakefit", "status": "NDR", "payment_mode": "COD",
            "cod_amount": 399, "address": dict(address), "next_attempt": None, "opted_out": False,
            "timeline": [{"at": at, "event": "DELIVERY_FAILED", "detail": reason}]}
        return awb

    def bookings(self, awb: str) -> int:
        return self.count(awb, "REATTEMPT_SCHEDULED")

    def count(self, awb: str, event: str) -> int:
        return Counter(e["event"] for e in self.shipments[awb]["timeline"])[event]

    def writes(self) -> int:
        return sum(method == "POST" for method, _ in self.calls)

    # Transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.latency:
            await asyncio.sleep(self.latency)
        path = request.url.path
        self.calls.append((request.method, path))
        if self.rate_limit is not None and len(self.calls) > self.rate_limit:
            return self._error(429, "RATE_LIMITED", {"retry-after": "40"})
        if request.method == "GET":
            return self._read(request, path)
        body = json.loads(request.content or b"{}")
        if path == "/v1/sandbox/tenants":
            return httpx.Response(201, json={"api_key": "tms_sandbox_key"})
        if path == "/v1/sandbox/ndr":
            awb = self.add_ndr(body["reason_code"], body["language"], body["customer_name"])
            return httpx.Response(201, json=next(n for n in self.ndrs if n["awb"] == awb))
        return self._write(request, path, body)

    @staticmethod
    def _error(status: int, code: str, headers=None) -> httpx.Response:
        return httpx.Response(status, json={"error": {"code": code, "message": "x"}},
                              headers=headers)

    def _read(self, request, path) -> httpx.Response:
        if self.read_faults:
            fault = self.read_faults.popleft()
            if fault == "timeout":
                raise httpx.ReadTimeout("lost", request=request)
            if fault != "ok":
                return self._error(int(fault), "INTERNAL")
        if path == "/v1/ndr":
            return self._list(request.url.params)
        if match := re.fullmatch(r"/v1/pincodes/(\d+)", path):
            pin = match[1]
            valid = len(pin) == 6
            return httpx.Response(200, json={
                "pincode": pin, "valid": valid, "serviceable": valid and pin != "999999"})
        awb = path.rsplit("/", 1)[1]
        if awb not in self.shipments:
            return self._error(404, "NOT_FOUND")
        if self.stale_reads and awb in self._stale:
            self.stale_reads -= 1
            return httpx.Response(200, json=self._stale[awb])
        return httpx.Response(200, json=self.shipments[awb])

    def _list(self, params) -> httpx.Response:
        page, size = int(params.get("page", 1)), min(int(params.get("per_page", 50)), 50)
        if awb := params.get("awb"):
            rows = [{**n, "status": self._ndr_status(n)} for n in self.ndrs if n["awb"] == awb]
        else:
            wanted = params.get("status", "open")
            rows = [n for n in self.ndrs if self._ndr_status(n) == wanted]
        more = page * size < len(rows)
        return httpx.Response(200, json={
            "data": rows[(page - 1) * size:page * size], "page": page, "per_page": size,
            "total": len(rows), "next_page": page + 1 if more else None})

    def _ndr_status(self, ndr) -> str:
        return "open" if self.shipments[ndr["awb"]]["status"] == "NDR" else "closed"

    def _write(self, request, path, body) -> httpx.Response:
        fault = self.write_faults.popleft() if self.write_faults else "ok"
        if fault == "connect_error":
            raise httpx.ConnectError("refused", request=request)
        if fault == "429":
            return self._error(429, "RATE_LIMITED", {"retry-after": "7"})
        if fault == "timeout_before":
            raise httpx.ReadTimeout("lost", request=request)
        if fault == "500_before":
            return self._error(500, "INTERNAL")
        key = request.headers.get("idempotency-key")
        self.keys.append(key)
        _, _, _, awb, action = path.split("/")
        if awb not in self.shipments:
            return self._error(404, "NOT_FOUND")
        self._stale[awb] = copy.deepcopy(self.shipments[awb])
        if self.honour_keys and key in self.replies:
            response = httpx.Response(200, json=self.replies[key],
                                      headers={"idempotent-replay": "true"})
        else:
            response = self._apply(awb, action, body)
            if response.status_code == 200 and key:
                self.replies[key] = response.json()
        if fault == "timeout_after":
            raise httpx.ReadTimeout("lost", request=request)
        if fault == "500_after":
            return self._error(500, "INTERNAL")
        if fault == "garbage_after":
            return httpx.Response(200, text="<html>")
        return response

    def _apply(self, awb, action, body) -> httpx.Response:
        ship = self.shipments[awb]
        if ship["opted_out"] and action != "opt-out":
            return self._error(409, "OPTED_OUT")
        if action == "reattempt":
            try:
                day = date.fromisoformat(body["date"])
            except ValueError:
                return self._error(422, "BAD_DATE")
            if not self.today <= day <= self.today + timedelta(days=3) or day.weekday() == 6:
                return self._error(422, "BAD_DATE")
            if body["slot"] not in ("morning", "afternoon", "evening"):
                return self._error(422, "BAD_SLOT")
            # No check for an existing booking or a return: neither does the real TMS.
            ship["status"] = "REATTEMPT_SCHEDULED"
            ship["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            note = f": {body['note']}" if body.get("note") else ""
            event, detail = "REATTEMPT_SCHEDULED", f"{body['date']} {body['slot']}{note}"
        elif action == "address":
            if not re.fullmatch(r"\d{6}", body["pincode"]):
                return self._error(422, "BAD_PINCODE")
            if body["pincode"] == "999999":
                return self._error(422, "NOT_SERVICEABLE")
            if len(body["line1"]) < 5:
                return self._error(422, "BAD_ADDRESS")
            ship["address"] = {k: body.get(k) for k in ("line1", "landmark", "city", "pincode")}
            event, detail = "ADDRESS_UPDATED", f"{body['line1']}, {body['pincode']}"
        elif action == "payment-mode":
            ship["payment_mode"] = "PREPAID_PENDING"
            ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
            event, detail = "PAYMENT_LINK_SENT", ship["payment_link"]
        elif action == "rto":
            ship["status"] = "RTO_CONFIRMED"
            event, detail = "RTO_CONFIRMED", body.get("reason", "")
        elif action == "opt-out":
            ship["opted_out"] = True
            event, detail = "CUSTOMER_OPTED_OUT", ""
        else:
            return self._error(404, "NOT_FOUND")
        ship["timeline"].append({"at": datetime.now(timezone.utc).isoformat(), "event": event,
                                 "detail": detail})
        return httpx.Response(200, json={k: ship.get(k) for k in (
            "awb", "status", "next_attempt", "address", "payment_mode", "payment_link",
            "opted_out")})
