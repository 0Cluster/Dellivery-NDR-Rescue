from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # App & Security
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173"
    phone_hmac_pepper: str = "dev-insecure-pepper-change-me"
    data_encryption_key: str = ""

    # Database
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/dellivery_ndr"

    # Dellivery TMS Sandbox
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_rpm: int = Field(default=25, ge=1, le=30)
    tms_poll_interval_seconds: int = Field(default=60, ge=5)
    tms_write_max_retries: int = Field(default=3, ge=0, le=10)
    tms_request_timeout_seconds: float = Field(default=8.0, gt=0.5)
    tms_retry_base_seconds: float = Field(default=0.3, ge=0.0)
    tms_retry_max_seconds: float = Field(default=3.0, ge=0.0)
    tms_max_retry_after_seconds: float = Field(default=60.0, ge=0.0)

    # LLM (Gemini 3.5 Flash-Lite — Google AI Studio key, masked context only)
    llm_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = 12.0
    usd_to_inr: float = 86.0

    # Conversation & Evaluation
    reminder_delay_seconds: int = 900
    escalation_after_reminder_seconds: int = 1800
    timezone: str = "Asia/Kolkata"
    enable_eval_hooks: bool = True
    enable_background_loops: bool = False

    # Honest cost reporting (Track B G1): actual pilot vs hypothetical WhatsApp projection
    pilot_monthly_infra_inr: float = Field(default=0.0, ge=0.0)
    whatsapp_session_cost_inr_low: float = Field(default=0.35, ge=0.0)
    whatsapp_session_cost_inr_high: float = Field(default=0.88, ge=0.0)
    rescue_cost_ceiling_inr: float = Field(default=10.0, gt=0.0)

    # Data & Track C feature flags (off by default)
    data_dir: str = "./1797841775583-dellivery_pack_v1.1"
    # Optional override for the built frontend directory served by FastAPI.
    # Empty uses the packaged app/static bundle (single-service Railway deploy).
    frontend_dist_dir: str = ""
    enable_pincode_serviceability: bool = True
    pincode_cache_ttl_seconds: int = 600
    enable_voice_fallback: bool = False
    voice_provider: str = "mock"  # mock | twilio
    voice_allowed_start_hour_ist: int = Field(default=9, ge=0, le=23)
    voice_allowed_end_hour_ist: int = Field(default=20, ge=1, le=24)
    voice_calling_hours_override: bool = False
    voice_twilio_account_sid: str = ""
    voice_twilio_auth_token: str = ""
    voice_twilio_from_number: str = ""
    voice_public_base_url: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def normalized_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return "postgresql+asyncpg://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+asyncpg://" + url[len("postgresql://") :]
        return url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
