"""Environment settings and per-brand permissions."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

TMS_HARD_LIMIT_PER_MINUTE = 30


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RESQ_", env_file=".env", extra="ignore")

    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_rate_limit: int = Field(25, ge=1, lt=TMS_HARD_LIMIT_PER_MINUTE)
    tms_rate_window_s: float = Field(60.0, gt=0)
    tms_timeout_s: float = Field(12.0, gt=0)
    tms_max_attempts: int = Field(5, ge=1)
    tms_backoff_base_s: float = Field(0.5, ge=0)
    tms_backoff_cap_s: float = Field(8.0, ge=0)
    tms_cache_ttl_s: float = Field(20.0, ge=0)

    db_path: str = "resq.db"
    # Fernet key. When empty, a key file is created beside the database.
    secret_key: str = ""

    # Delays before each reconciliation read. More than one read is needed
    # before a resend, because a single read could be stale.
    reconcile_delays_s: tuple[float, ...] = (0.5, 2.0, 5.0)
    reconcile_min_clear_reads: int = Field(2, ge=2)
    write_max_sends: int = Field(3, ge=1)
    operation_lease_s: float = Field(60.0, gt=0)
    # The TMS has no cancel call: a second date is recorded as a second booking.
    allow_rebooking: bool = False

    # Without a model and a key, RESQ uses rules only. The base URL is needed for
    # openai-compatible and optional for the other two.
    llm_provider: Literal["openai-compatible", "gemini", "anthropic"] = "openai-compatible"
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: str = Field("", repr=False)
    llm_effort: Literal["low", "medium", "high"] = "low"  # how much the model thinks; gemini and anthropic
    llm_timeout_s: float = Field(6.0, gt=0)
    llm_inr_per_million_input: float = Field(0.0, ge=0)
    llm_inr_per_million_output: float = Field(0.0, ge=0)

    brands_file: str = ""
    support_contact: str = ""  # shown to customers only when set
    max_misses: int = Field(3, ge=1)
    # Operations console. Without a password it answers only requests from this machine.
    console_password: str = Field("", repr=False)
    tms_api_key: str = Field("", repr=False)  # the desk's own TMS account
    poll_interval_s: float = Field(120.0, ge=0)  # 0 turns NDR polling off
    enable_simulator: bool = True
    contact_hours: tuple[int, int] = (9, 21)  # IST; reminders and calls wait outside these

    # Used only for the savings estimate.
    rto_cost_inr: float = Field(175.0, ge=0)
    message_cost_inr: float = Field(0.145, ge=0)
    call_cost_inr: float = Field(0.0, ge=0)

    # Voice fallback needs this switch and the brand's own voice_fallback.
    voice_enabled: bool = False
    voice_provider: Literal["simulator", "twilio", "exotel"] = "simulator"
    voice_from: str = ""
    voice_account: str = ""
    voice_key: str = Field("", repr=False)  # Exotel only
    voice_token: str = Field("", repr=False)
    voice_api_base: str = ""  # overrides the provider's default address
    voice_exotel_app: str = ""  # id of the Exotel call flow
    public_url: str = ""  # needed for key presses on Twilio calls

    # Voice notes: Gemini writes down what the customer said. A recording cannot be masked first,
    # so this is a separate switch and stays off unless someone decides to turn it on.
    voice_notes: bool = False
    voice_note_model: str = ""  # empty: the same model as RESQ_LLM_MODEL
    voice_note_timeout_s: float = Field(25.0, gt=0)

    # A real WhatsApp number through Meta's Cloud API. All four are needed.
    whatsapp_phone_number_id: str = Field("", pattern=r"^\d*$")
    whatsapp_token: str = Field("", repr=False)
    whatsapp_app_secret: str = Field("", repr=False)
    whatsapp_verify_token: str = Field("", repr=False)
    whatsapp_api_base: str = "https://graph.facebook.com/v26.0"

    # A Telegram bot for chats from real phones. The token from @BotFather is all it needs.
    telegram_bot_token: str = Field("", repr=False)

    enable_eval_hooks: bool = Field(False, validation_alias="ENABLE_EVAL_HOOKS")

    @property
    def whatsapp_enabled(self) -> bool:
        return bool(self.whatsapp_phone_number_id and self.whatsapp_token and self.whatsapp_app_secret
                    and self.whatsapp_verify_token)

    @property
    def llm_enabled(self) -> bool:
        has_address = self.llm_base_url or self.llm_provider != "openai-compatible"
        return bool(has_address and self.llm_model and self.llm_api_key)


Permission = Literal["reattempt", "address", "payment-mode", "rto"]


class BrandConfig(BaseModel):
    """What RESQ may do for one brand. Checked in code after the customer confirms and
    before any write, so neither a customer nor the LLM can widen it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    tone: Literal["friendly", "formal"] = "friendly"
    languages: tuple[Literal["en", "hi", "hinglish", "ta"], ...] = ("en", "hi", "hinglish", "ta")
    allow_reschedule: bool = True
    allow_address_edit: bool = True
    allow_prepaid: bool = True
    allow_rto: bool = True
    escalate_on: tuple[Literal["fraud", "uncertain_order", "discount"], ...] = ("fraud", "uncertain_order")
    reminder_after_minutes: int = Field(120, ge=1)
    # Wait after the reminder, and again after a voice call, before a person takes over.
    handoff_after_minutes: int = Field(120, ge=1)
    voice_fallback: bool = False

    def allows(self, action: Permission) -> bool:
        return {"reattempt": self.allow_reschedule, "address": self.allow_address_edit,
                "payment-mode": self.allow_prepaid, "rto": self.allow_rto}.get(action, False)


# The pilot pack names these brands but gives no rules for them. Every action the client
# asked for is therefore allowed until a brand says otherwise in RESQ_BRANDS_FILE.
PILOT_BRANDS = ("Bewakoof", "boAt", "Bombay Shaving Co", "Lenskart Lite", "Mamaearth", "Plum",
                "Snitch", "Sugar Cosmetics", "The Souled Store", "Wakefit")


class BrandDirectory:
    def __init__(self, path: str = ""):
        self._brands = {name.lower(): BrandConfig(name=name) for name in PILOT_BRANDS}
        if path:
            for entry in json.loads(Path(path).read_text(encoding="utf-8")):
                brand = BrandConfig(**entry)
                self._brands[brand.name.lower()] = brand

    def get(self, name: str) -> BrandConfig:
        """An unknown brand may only be handed to a person."""
        return self._brands.get(name.lower()) or BrandConfig(
            name=name, allow_reschedule=False, allow_address_edit=False, allow_prepaid=False,
            allow_rto=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()
