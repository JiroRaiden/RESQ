from datetime import date, datetime, time, timedelta

import pytest
from cryptography.fernet import Fernet

from app.agent import Agent
from app.config import BrandDirectory, Settings
from app.crypto import Cipher
from app.db import Database
from app.ingest import Ingestor
from app.llm import LanguageModel
from app.operations import IST, OperationService
from app.tenants import TMSGateway
from app.voice_fallback import VoiceFallback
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
        self.hour = 9
        self.brands = BrandDirectory()
        self.llm_transport = None
        self.voice_transport = None
        self.minutes = 0
        self.start()
        self.tenant = self.gateway.register("tms_test_key")
        self.conversation = None

    def start(self):
        self.db = Database(self.path)
        self.cipher = Cipher(self.settings.secret_key)
        self.gateway = TMSGateway(self.db, self.cipher, self.settings, transport=self.tms,
                                  sleep=no_sleep)
        self.ops = OperationService(self.db, self.cipher, self.gateway, self.settings,
                                    today=lambda: self.today, now=lambda: self.clock,
                                    sleep=no_sleep)
        self.ingestor = Ingestor(self.db, self.cipher, self.gateway)
        self.llm = LanguageModel(self.settings, self.db, self.llm_transport)
        self.voice = VoiceFallback(self.settings, self.voice_transport)
        self.agent = Agent(self.db, self.cipher, self.gateway, self.ops, self.ingestor, self.settings,
                           self.brands, self.llm, self.voice,
                           now=lambda: datetime.combine(self.today, time(self.hour), IST) + timedelta(minutes=self.minutes))

    def restart(self, seconds_later=120):
        self.db.close()
        self.clock += seconds_later
        self.start()

    async def run(self, awb, action, payload=None, **kwargs):
        return await self.ops.execute(self.tenant, awb, action, payload, **kwargs)

    async def open(self, reason="CUSTOMER_NOT_REACHABLE", language="en", **ndr):
        """Create an NDR, start its conversation and return the AWB and opening message."""
        awb = self.tms.add_ndr(reason, language, **ndr)
        self.conversation, sent = await self.agent.start(self.tenant, awb)
        return awb, sent[0]

    async def say(self, *texts):
        """Send customer messages in order and return the last reply."""
        sent = []
        for text in texts:
            sent = await self.agent.receive(self.conversation, text)
        return sent[0] if sent else None

    @property
    def state(self):
        return self.db.one("SELECT state FROM conversations WHERE id=?", (self.conversation,))["state"]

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
