"""Start-up rules that matter once RESQ is hosted."""

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app, fcntl


@pytest.mark.skipif(fcntl is None, reason="needs flock")
def test_a_second_process_on_the_same_database_is_refused(tmp_path):
    settings = Settings(_env_file=None, db_path=str(tmp_path / "resq.db"))
    with TestClient(create_app(settings)) as first:
        assert first.get("/healthz").json() == {"status": "ok"}
        with pytest.raises(RuntimeError, match="one process"):
            with TestClient(create_app(settings)):
                pass
    with TestClient(create_app(settings)) as after_a_restart:
        assert after_a_restart.get("/healthz").status_code == 200


@pytest.mark.parametrize("enabled,status", [(True, 422), (False, 404)])
def test_the_evaluation_routes_follow_their_switch(tmp_path, monkeypatch, enabled, status):
    monkeypatch.setenv("ENABLE_EVAL_HOOKS", str(enabled).lower())
    settings = Settings(_env_file=None, db_path=str(tmp_path / "resq.db"))
    with TestClient(create_app(settings)) as http:
        assert http.post("/api/eval/conversations", json={}).status_code == status
