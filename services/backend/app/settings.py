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

    # Writes the call summaries, with openai_api_key.
    summary_model: str = "gpt-6-luna"

    gemini_api_key: SecretStr | None = None
    gemini_live_model: str = "gemini-4-live"
    gemini_live_voice: str = "Sulafat"
    gemini_live_language: str = "hi-IN"
    gemini_live_silence_ms: int = 500
    # LOW start misses short answers such as "haan". The session ignores cut-offs with no speech.
    gemini_live_start_sensitivity: Literal["LOW", "HIGH"] = "HIGH"
    gemini_live_end_sensitivity: Literal["LOW", "HIGH"] = "HIGH"

    # Exotel sends these as HTTP Basic auth. Calls are refused while they are unset.
    exotel_ws_user: str | None = None
    exotel_ws_password: SecretStr | None = None

    # The app role, which cannot bypass row-level security. Unset: sample data and JSON logs only.
    database_url: SecretStr | None = None
    # The owner role. Used by migrations and the admin command line, never by a running server.
    database_owner_url: SecretStr | None = None
    session_hours: int = 12
    cookie_secure: bool = True

    # Browser test page. Off unless you are testing on your own machine.
    dev_client: bool = False
    # With a database, browser calls act as this caller dialling this line. No caller set: each
    # call comes from a new made-up number, so the agent knows nothing from earlier tests.
    dev_line: str = "+918000000000"
    dev_caller: str = ""

    playback_lead_ms: int = 200
    barge_in_ms: int = 300
    max_call_seconds: int = 900

    # Every call is recorded, and the caller is told so in the greeting.
    record_calls: bool = True
    data_dir: str = "var"


@lru_cache
def get_settings() -> Settings:
    return Settings()
