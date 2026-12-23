from datetime import date

import pytest
from cryptography.fernet import Fernet

from app.config import Settings
from app.crypto import Cipher
from app.db import Database
from app.ingest import Ingestor
from app.operations import OperationService
from app.tenants import TMSGateway
from tests.fake_tms import FakeTMS

TODAY = date(2026, 12, 23)  # a Wednesday: the window is Wed-Sat


async def no_sleep(_seconds):
    return None


class Rig:
    """RESQ core wired to a fake TMS. `restart()` models a crash and a new process."""

    def __init__(self, path, tms, **overrides):
        self.path, self.tms = str(path), tms
        self.settings = Settings(_env_file=None, db_path=self.path,
                                 secret_key=Fernet.generate_key().decode(),
                                 tms_rate_limit=29, tms_rate_window_s=0.001,
                                 tms_backoff_base_s=0, **overrides)
        self.clock = 1_000.0
        self.today = TODAY
        self.start()
        self.tenant = self.gateway.register("tms_test_key")

    def start(self):
        self.db = Database(self.path)
        self.cipher = Cipher(self.settings.secret_key)
        self.gateway = TMSGateway(self.db, self.cipher, self.settings, transport=self.tms,
                                  sleep=no_sleep)
        self.ops = OperationService(self.db, self.cipher, self.gateway, self.settings,
                                    today=lambda: self.today, now=lambda: self.clock,
                                    sleep=no_sleep)
        self.ingestor = Ingestor(self.db, self.cipher, self.gateway)

    def restart(self, seconds_later=120):
        self.db.close()
        self.clock += seconds_later
        self.start()

    async def run(self, awb, action, payload=None, **kwargs):
        return await self.ops.execute(self.tenant, awb, action, payload, **kwargs)

    def events(self, awb):
        return [r["event_type"] for r in self.db.all(
            "SELECT event_type FROM shipment_events WHERE awb=? ORDER BY seq", (awb,))]

    def operations(self, awb):
        return self.db.all("SELECT * FROM tms_operations WHERE awb=? ORDER BY rowid", (awb,))


@pytest.fixture
def tms():
    return FakeTMS(TODAY)


@pytest.fixture
def rig(tmp_path, tms):
    rig = Rig(tmp_path / "resq.db", tms)
    yield rig
    rig.db.close()
