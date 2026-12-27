"""Console, simulator and metrics through HTTP."""

from datetime import datetime, time

import pytest
from fastapi.testclient import TestClient

from app.board import priority
from app.config import Settings
from app.main import Services, create_app
from app.operations import IST
from app.console import _failures, console, simulator
from tests.conftest import TODAY
from tests.fake_tms import FakeTMS

NAME, PHONE = "Zoya Merchant", "9812345678"


@pytest.fixture
def tms():
    return FakeTMS(TODAY, 0)


@pytest.fixture
def make(tmp_path, tms):
    opened = []

    def build(host="127.0.0.1", base="http://127.0.0.1", signed_in=True, **overrides):
        _failures.clear()
        settings = Settings(_env_file=None, db_path=str(tmp_path / f"{len(opened)}.db"), tms_backoff_base_s=0, tms_api_key="k",
                            poll_interval_s=0, reconcile_delays_s=(0, 0, 0), tms_rate_window_s=0.001, **overrides)
        services = Services(settings, tms_transport=tms)
        services.operations._today = lambda: TODAY
        services.agent._now = lambda: datetime.combine(TODAY, time(9), IST)
        http = TestClient(create_app(settings, services), client=(host, 1), base_url=base)
        http.__enter__()
        opened.append(http)
        http.services = services
        if signed_in:
            assert http.post("/api/session", json={"name": "Ritu", "password": settings.console_password}).status_code == 200
        return http
    yield build
    for http in opened:
        http.__exit__(None, None, None)


def customer(http, *texts, reason="CUSTOMER_NOT_REACHABLE", language="en"):
    created = http.post("/api/simulator/customers", json={"reason": reason, "language": language}).json()
    for text in texts:
        assert http.post(f"/api/simulator/conversations/{created['conversation_id']}/messages", json={"text": text}).status_code == 200
    return created


def detail(http, c):
    return http.get(f"/api/console/shipments/{c['tenant_id']}/{c['awb']}").json()


# Access

def test_every_console_route_needs_a_session(make):
    http = make(signed_in=False)
    paths = [(m, r.path) for router in (console, simulator) for r in router.routes for m in r.methods]
    assert len(paths) >= 15
    for method, path in paths:
        path = path.replace("{conversation_id}", "0" * 32).replace("{operation_id}", "0" * 32).replace("{call_id}", "0" * 32)
        assert http.request(method, path, json={}).status_code == 401, path


def test_without_a_password_only_this_machine_may_sign_in(make):
    assert make(signed_in=False).post("/api/session", json={"name": "Ritu"}).status_code == 200
    for blocked in (dict(host="10.0.0.9"), dict(base="http://evil.example")):
        assert make(signed_in=False, **blocked).post("/api/session", json={"name": "Ritu"}).status_code == 403
    proxied = make(signed_in=False)
    assert proxied.post("/api/session", json={"name": "Ritu"}, headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 403


def test_password_and_attempt_limit(make):
    http = make(host="10.0.0.9", base="https://resq.example", signed_in=False, console_password="correct horse")
    assert http.post("/api/session", json={"name": "Ritu", "password": "correct horse"}).status_code == 200
    assert http.get("/api/console/queue").status_code == 200
    for _ in range(10):
        assert http.post("/api/session", json={"name": "Ritu", "password": "x"}).status_code == 401
    assert http.post("/api/session", json={"name": "Ritu", "password": "correct horse"}).status_code == 429


def test_a_stolen_vault_value_is_not_a_session(make):
    http = make(signed_in=False)
    http.cookies.set("resq_session", http.services.cipher.seal({"name": "x"}).decode())
    assert http.get("/api/console/queue").status_code == 401


def test_simulator_can_be_switched_off(make):
    http = make(enable_simulator=False)
    assert http.post("/api/simulator/customers", json={"reason": "ADDRESS_ISSUE", "language": "en"}).status_code == 404


def test_page_is_served_with_a_policy(make):
    page = make().get("/")
    assert page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"]


# Queue and metrics

def test_statuses_filters_and_metrics(make):
    http = make()
    rescued = customer(http, "24 December evening", "yes")
    returned = customer(http, "cancel the order", "yes", reason="CUSTOMER_REFUSED")
    stopped = customer(http, "STOP", language="hi")
    person = customer(http, "this is fraud")
    active = customer(http, "24 December evening")  # said a date, never said yes
    q = http.get("/api/console/queue").json()
    status = {r["awb"]: r["status"] for r in q["rows"]}
    assert [status[c["awb"]] for c in (rescued, returned, stopped, person, active)] == [
        "RESCUED", "RTO_CONFIRMED", "OPTED_OUT", "NEEDS_HUMAN", "ACTIVE"]
    assert q["rows"][0]["awb"] == person["awb"]
    only = http.get("/api/console/queue", params={"status": "RESCUED"}).json()
    assert [r["awb"] for r in only["rows"]] == [rescued["awb"]] and only["counts"]["ACTIVE"] == 1
    assert http.get("/api/console/queue", params={"language": "hi"}).json()["total"] == 1
    assert http.get("/api/console/queue", params={"reason": "CUSTOMER_REFUSED"}).json()["total"] == 1
    assert http.get("/api/console/queue", params={"until": "2020-01-01"}).json()["total"] == 0

    m = http.get("/api/console/metrics").json()
    assert (m["contacted"], m["resolved"], m["rescued"], m["rescued_pct"], m["rto_confirmed"]) == (5, 2, 1, 20.0, 1)
    assert m["waiting_for_person"] == 1 and m["taken_over"] == 0 and m["median_minutes"] is not None
    messages = http.services.db.one("SELECT COUNT(*) FROM messages WHERE sender<>'customer'")[0]
    assert m["estimate"]["net_inr"] == round(175 - messages * 0.145, 2)


def test_an_unconfirmed_booking_is_never_rescued(make, tms):
    http = make()
    c = customer(http, "24 December evening", "yes")
    for state, sync in (("UNKNOWN", "CHECKING"), ("ESCALATED", "NEEDS_CHECK"), ("FAILED", "REJECTED"), ("IN_PROGRESS", "CHECKING")):
        with http.services.db.transaction() as tx:
            tx.execute("UPDATE tms_operations SET state=?", (state,))
        assert http.get("/api/console/metrics").json()["rescued"] == 0
        row = http.get("/api/console/queue").json()["rows"][0]
        assert row["status"] != "RESCUED" and row["sync"] == sync
    assert detail(http, c)["writes"][0]["sync"] == "CHECKING"


def test_a_return_after_a_booking_is_not_a_rescue(make):
    http = make()
    c = customer(http, "24 December evening", "yes")
    http.post(f"/api/console/conversations/{c['conversation_id']}/take-over", json={})
    r = http.post(f"/api/console/conversations/{c['conversation_id']}/action", json={"action": "rto"})
    if r.json()["outcome"] == "CONFIRMED":
        m = http.get("/api/console/metrics").json()
        assert (m["rescued"], m["rto_confirmed"], m["taken_over"]) == (0, 1, 1)
    else:
        pytest.fail(r.text)


def test_empty_database(make):
    http = make()
    m = http.get("/api/console/metrics").json()
    assert m["contacted"] == 0 and m["rescued_pct"] is None and m["median_minutes"] is None and m["estimate"]["net_inr"] == 0
    assert http.get("/api/console/queue").json()["rows"] == []


# Personal data

def test_details_are_masked_until_revealed_and_the_view_is_recorded(make, tms):
    http = make()
    c = customer(http, f"my name is {NAME}, call {PHONE}")
    body = http.get(f"/api/console/shipments/{c['tenant_id']}/{c['awb']}")
    for secret in (NAME, PHONE, "9167021521", "Demo Customer"):
        assert secret not in body.text
    assert detail(http, c)["customer"]["phone"] == "[PHONE]"
    # The switch cannot be passed as a parameter, which would skip the record.
    assert http.get(body.request.url.path, params={"reveal": "true"}).json()["revealed"] is False
    shown = http.post(f"/api/console/shipments/{c['tenant_id']}/{c['awb']}/reveal")
    assert PHONE in shown.text and shown.json()["customer"]["name"] == "Demo Customer"
    last = detail(http, c)["timeline"][-1]
    assert last["type"] == "PERSONAL_DATA_VIEWED" and last["actor"] == "Ritu"
    for path in ("/api/console/queue", "/api/console/metrics"):
        assert PHONE not in http.get(path).text


# Operating

def test_takeover_reply_book_resume(make, tms):
    http = make()
    c = customer(http, "24 December evening")
    base = f"/api/console/conversations/{c['conversation_id']}"
    assert http.post(f"{base}/reply", json={"text": "hi", "message_id": "abcdefgh"}).status_code == 409
    assert http.post(f"{base}/take-over", json={}).status_code == 200
    silent = http.post(f"/api/simulator/conversations/{c['conversation_id']}/messages", json={"text": "yes"})
    assert silent.json() == {"messages": []}
    assert http.post(f"{base}/reply", json={"text": "Booking it now", "message_id": "abcdefgh"}).status_code == 200
    done = http.post(f"{base}/action", json={"action": "reattempt", "payload": {"date": "2026-12-24", "slot": "evening"}})
    assert done.json()["outcome"] == "CONFIRMED"
    assert detail(http, c)["owner"] == "Ritu"
    assert http.post(f"{base}/resume").status_code == 200
    d = detail(http, c)
    assert d["status"] == "RESCUED" and d["owner"] is None and tms.writes() == 2  # one creates the test parcel
    assert [m["sender"] for m in d["messages"]] == ["agent", "customer", "agent", "customer", "human"]


def test_skip_wait_sends_the_reminder_once(make):
    http = make()
    c = customer(http)
    for _ in range(3):
        http.post(f"/api/simulator/conversations/{c['conversation_id']}/skip-wait")
    d = detail(http, c)
    assert len(d["messages"]) == 2 and d["status"] == "NEEDS_HUMAN"


def test_sync_and_outreach(make, tms):
    http = make()
    for _ in range(3):
        tms.add_ndr("ADDRESS_ISSUE", "en")
    assert http.post("/api/console/sync").json() == {"new": 3}
    assert http.get("/api/console/queue").json()["counts"]["NOT_CONTACTED"] == 3
    assert http.post("/api/console/outreach", json={"count": 2}).json() == {"started": 2}
    tms.add_ndr("ADDRESS_ISSUE", "en")
    http.post("/api/console/sync")  # newer, but it must not push the open chats down
    assert [r["status"] for r in http.get("/api/console/queue").json()["rows"]] == ["ACTIVE"] * 2 + ["NOT_CONTACTED"] * 2
    row = http.get("/api/console/queue", params={"status": "NOT_CONTACTED"}).json()["rows"][0]
    assert http.post("/api/console/outreach", json={"awb": row["awb"], "tenant_id": row["tenant_id"]}).json() == {"started": 1}


def test_live_tms_view_has_no_address(make):
    http = make()
    c = customer(http, "24 December evening", "yes")
    body = http.get(f"/api/console/shipments/{c['tenant_id']}/{c['awb']}/tms").json()
    assert body["next_attempt"]["slot"] == "evening" and "address" not in body


def test_unknown_things_are_404(make):
    http = make()
    assert http.get("/api/console/shipments/x/y").status_code == 404
    assert http.get("/api/console/shipments/x/y/tms").status_code == 404
    assert http.post(f"/api/console/conversations/{'0' * 32}/take-over", json={}).status_code == 404


def test_sandbox_account_is_created_once_when_no_key_is_set(make):
    http = make()
    http.services.settings = http.services.settings.model_copy(update={"tms_api_key": ""})
    assert customer(http)["tenant_id"] == customer(http)["tenant_id"]
    assert http.services.db.one("SELECT COUNT(*) FROM tms_tenants WHERE desk=1")[0] == 1


def test_voice_webhook_rejects_unsigned_requests(make):
    http = make(voice_enabled=True, voice_provider="twilio", voice_from="+91", voice_account="a", voice_token="t",
                public_url="https://resq.example")
    assert http.post(f"/api/voice/twilio/{'0' * 32}", content="Digits=9").status_code == 403


def test_a_local_session_does_not_work_from_elsewhere(make):
    http = make()
    assert http.get("/api/console/queue").status_code == 200
    assert http.get("/api/console/queue", headers={"X-Forwarded-For": "1.2.3.4"}).status_code == 401


# Save these first

def test_the_ranking_adds_fixed_points():
    assert priority(1300, 2, "FUTURE_DELIVERY_REQUESTED") == {"score": 100, "parts": {"value": 40, "attempts": 30, "reason": 30}}
    assert [priority(v, 1, "ADDRESS_ISSUE")["parts"]["value"] for v in (None, 0, 399, 400, 799, 800, 1200)] == [10, 10, 10, 20, 20, 30, 40]
    assert priority(None, None, "SOMETHING_NEW")["score"] == 30


def test_save_these_first_lists_open_parcels_by_score_and_outreach_follows_it(make, tms):
    http = make()
    parcels = {name: tms.add_ndr(reason, "en") for name, reason in (
        ("refused", "CUSTOMER_REFUSED"), ("later", "FUTURE_DELIVERY_REQUESTED"), ("dear", "CUSTOMER_REFUSED"), ("address", "ADDRESS_ISSUE"))}
    next(n for n in tms.ndrs if n["awb"] == parcels["dear"])["cod_amount"] = 1649
    done = customer(http, "24 December evening", "yes")
    http.post("/api/console/sync")
    found = http.get("/api/console/queue", params={"urgent": "true"}).json()
    # 40+30+5, then 10+30+30, 10+30+20 and 10+30+5
    assert [(r["awb"], r["priority"]["score"]) for r in found["rows"]] == [
        (parcels["dear"], 75), (parcels["later"], 70), (parcels["address"], 60), (parcels["refused"], 45)]
    assert done["awb"] not in {r["awb"] for r in found["rows"]}
    http.post("/api/console/outreach", json={"count": 2})
    started = {r["awb"] for r in http.get("/api/console/queue", params={"status": "ACTIVE"}).json()["rows"]}
    assert started == {parcels["dear"], parcels["later"]}


@pytest.mark.parametrize("name", ["inter.woff2", "inter-rupee.woff2", "jetbrains-mono.woff2"])
def test_the_page_brings_its_own_fonts(make, name):
    http = make(signed_in=False)
    page, font = http.get("/"), http.get(f"/fonts/{name}")
    assert f"url(/fonts/{name})" in page.text and "font-src 'self'" in page.headers["content-security-policy"]
    assert font.content[:4] == b"wOF2" and font.headers["content-type"] == "font/woff2"


def test_only_the_fonts_are_served(make):
    http = make(signed_in=False)
    assert {http.get(f"/fonts/{name}").status_code for name in ("inter-LICENSE.txt", "..%2findex.html", "x")} <= {404, 422}
