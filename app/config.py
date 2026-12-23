"""Environment settings. Per-brand permissions are added here in Phase 4."""

from functools import lru_cache

from pydantic import Field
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
