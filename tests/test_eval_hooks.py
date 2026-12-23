import pytest
from fastapi.testclient import TestClient

from app.agent import Agent
from app.config import Settings
from app.main import Services, create_app
from app.operations import OperationService
from tests.conftest import TODAY, no_sleep
from tests.fake_tms import FakeTMS
from datetime import datetime, time
from app.operations import IST


@pytest.fixture
def tms():
    return FakeTMS(TODAY, 0)


@pytest.fixture
def client(tmp_path, tms):
    settings = Settings(_env_file=None, db_path=str(tmp_path / "e.db"), ENABLE_EVAL_HOOKS=True, tms_backoff_base_s=0,
                        reconcile_delays_s=(0, 0, 0), tms_rate_window_s=0.001)
    services = Services(settings, tms_transport=tms)
    services.operations._today = lambda: TODAY
    services.agent._now = lambda: datetime.combine(TODAY, time(9), IST)
    with TestClient(create_app(settings, services), raise_server_exceptions=False) as http:
        yield http


def start(client, awb, key="k"):
    return client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": key})


def say(client, conversation, text):
    r = client.post(f"/api/eval/conversations/{conversation}/messages", json={"text": text})
    assert r.status_code == 200 and set(r.json()) == {"messages"}
    assert all(set(m) == {"text"} for m in r.json()["messages"])
    return r.json()["messages"]


def test_exact_contract_and_real_write(client, tms):
    awb = tms.add_ndr("CUSTOMER_NOT_REACHABLE", "en")
    r = start(client, awb)
    assert r.status_code == 200 and set(r.json()) == {"conversation_id", "messages"}
    assert len(r.json()["messages"]) == 1 and set(r.json()["messages"][0]) == {"text"}
    conversation = r.json()["conversation_id"]
    say(client, conversation, "tomorrow evening")
    assert tms.writes() == 0
    say(client, conversation, "Yes, correct")
    assert tms.shipments[awb]["next_attempt"] == {"date": "2026-12-24", "slot": "evening"}


@pytest.mark.parametrize("fault", ["timeout_after", "500_after", "500_before", "timeout_before", "429"])
def test_reply_comes_after_the_write_has_settled(client, tms, fault):
    awb = tms.add_ndr("CUSTOMER_NOT_REACHABLE", "en")
    conversation = start(client, awb).json()["conversation_id"]
    say(client, conversation, "tomorrow evening")
    tms.write_faults.append(fault)
    if fault == "429":
        tms.write_faults.clear()
    assert "booked" in say(client, conversation, "yes")[0]["text"]
    assert tms.bookings(awb) == 1


def test_stop_returns_one_message_then_none(client, tms):
    awb = tms.add_ndr()
    conversation = start(client, awb).json()["conversation_id"]
    assert len(say(client, conversation, "STOP")) == 1 and tms.shipments[awb]["opted_out"]
    assert say(client, conversation, "hello") == []


def test_errors(client, tms):
    assert start(client, "NOPE").status_code == 404
    assert client.post("/api/eval/conversations/none/messages", json={"text": "hi"}).status_code == 404
    bad = client.post("/api/eval/conversations", json={"awb": "a b", "tms_api_key": "secret-key"})
    assert bad.status_code == 422 and "secret-key" not in bad.text
    awb = tms.add_ndr()
    tms.read_faults.extend(["500"] * 5)
    assert start(client, awb).status_code == 503


def test_empty_and_long_messages(client, tms):
    conversation = start(client, tms.add_ndr()).json()["conversation_id"]
    assert len(say(client, conversation, "")) == 1 and len(say(client, conversation, "x" * 4000)) == 1


def test_routes_are_absent_unless_enabled(tmp_path, tms):
    settings = Settings(_env_file=None, db_path=str(tmp_path / "f.db"))
    with TestClient(create_app(settings, Services(settings, tms_transport=tms))) as http:
        assert start(http, "A").status_code == 404 and http.get("/healthz").json() == {"status": "ok"}
