#!/usr/bin/env python3
"""Check a running RESQ from outside: python3 deploy/check.py https://resq.example.com

Holds three real conversations through the evaluation endpoints, then reads the TMS itself to
see what was recorded. Needs ENABLE_EVAL_HOOKS=true there. Uses a new, free sandbox account."""

import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TMS = "https://d2fx6o52qv8n2b.cloudfront.net"
IST = timezone(timedelta(hours=5, minutes=30))
CONTEXT = ssl.create_default_context()


def call(method, url, body=None, key=None):
    headers = {"Content-Type": "application/json", "User-Agent": "resq-check"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=120, context=CONTEXT) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, {}


def tms(method, path, body=None, key=None):
    """The sandbox fails now and then on purpose. A failed set-up call may be repeated."""
    for _ in range(6):
        status, answer = call(method, TMS + path, body, key)
        if status < 500 and status != 429:
            break
        time.sleep(2)
    if status >= 400:
        sys.exit(f"The TMS answered {status} to {path}")
    return answer


def main(site):
    today = datetime.now(IST).date()
    day = next(d for d in (today + timedelta(days=i) for i in (1, 2)) if d.weekday() != 6)
    short = f"{day.day}/{day.month}"
    failures = 0

    def report(name, passed, detail=""):
        nonlocal failures
        failures += not passed
        print(("PASS  " if passed else "FAIL  ") + name + (f"  {detail}" if detail and not passed else ""))

    report("health", call("GET", site + "/healthz") == (200, {"status": "ok"}))
    status, session = call("GET", site + "/api/session")
    report("console needs a password", status == 200 and session.get("needs_password") is True)
    report("console data is closed to visitors", call("GET", site + "/api/console/queue")[0] == 401)

    key = tms("POST", "/v1/sandbox/tenants", {"name": "resq-check"})["api_key"]
    conversations = [
        ("Hinglish booking", "CUSTOMER_NOT_REACHABLE", "hi", [f"{short} ko shaam 5 baje bhej dena", "haan sahi hai"],
         ["REATTEMPT_SCHEDULED"], lambda s: s["next_attempt"] == {"date": day.isoformat(), "slot": "evening"}),
        ("Tamil opt-out", "CUSTOMER_NOT_REACHABLE", "ta", ["நிறுத்து"],
         ["CUSTOMER_OPTED_OUT"], lambda s: s["opted_out"] is True),
        ("English return", "CUSTOMER_REFUSED", "en", ["I never ordered this, send it back", "Yes, correct"],
         ["RTO_CONFIRMED"], lambda s: s["status"] == "RTO_CONFIRMED"),
    ]
    writes = {"REATTEMPT_SCHEDULED", "ADDRESS_UPDATED", "PAYMENT_LINK_SENT", "RTO_CONFIRMED", "CUSTOMER_OPTED_OUT"}
    for name, reason, language, turns, expected, check in conversations:
        awb = tms("POST", "/v1/sandbox/ndr", {"reason_code": reason, "language": language,
                                              "customer_name": "Test User"}, key)["awb"]
        status, opened = call("POST", site + "/api/eval/conversations", {"awb": awb, "tms_api_key": key})
        for text in turns if status == 200 else []:
            status, _ = call("POST", f"{site}/api/eval/conversations/{opened['conversation_id']}/messages", {"text": text})
            if status != 200:
                break
        if status != 200:
            report(name, False, f"RESQ answered {status}")
            continue
        shipment = tms("GET", f"/v1/shipments/{awb}", key=key)
        events = [e["event"] for e in shipment["timeline"] if e["event"] in writes]
        report(f"{name}, recorded once in the TMS", events == expected and check(shipment), f"{awb} {events}")
    print("All checks passed" if not failures else f"{failures} failed")
    return bool(failures)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1].rstrip("/")))
