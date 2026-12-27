from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    voice_provider: Literal["gpt_live", "gemini_live"] = "gpt_live"
    agent_name: str = "Nira"
    org_name: str = "Demo Realty"

    openai_api_key: SecretStr | None = None
    gpt_live_model: str = "gpt-live-1.2"
    gpt_live_voice: str = "nira"
    gpt_live_speech_eagerness: Literal["low", "medium", "high"] = "low"
    gpt_live_backend_model: str = "gpt-6-luna"

    gemini_api_key: SecretStr | None = None
    gemini_live_model: str = "gemini-live-1"
    gemini_live_voice: str = "Kore"
    gemini_live_language: str = "hi-IN"
    gemini_live_silence_ms: int = 600

    # Exotel sends these as HTTP Basic auth. Calls are refused while they are unset.
    exotel_ws_user: str | None = None
    exotel_ws_password: SecretStr | None = None

    # Browser test page. Off unless you are testing on your own machine.
    dev_client: bool = False

    playback_lead_ms: int = 200
    barge_in_ms: int = 300
    max_call_seconds: int = 900

    # Audio is saved only for these consenting test numbers (comma-separated E.164).
    record_test_numbers: str = ""
    data_dir: str = "var"


@lru_cache
def get_settings() -> Settings:
    return Settings()
