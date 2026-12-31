from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.domain.common import DomainError
from app.domain.phones import normalize_phone


class Settings(BaseSettings):
    # A rejected value must not be repeated: it may be a phone number or a secret.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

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
    # How long Gemini waits by itself before it answers. Used only while turn_detector is "off".
    gemini_live_silence_ms: int = 800
    # HIGH start catches short answers like "haan"; LOW end lets callers pause mid-sentence.
    gemini_live_start_sensitivity: Literal["LOW", "HIGH"] = "HIGH"
    gemini_live_end_sensitivity: Literal["LOW", "HIGH"] = "LOW"
    gemini_live_temperature: float = 0.4

    # Exotel sends these as HTTP Basic auth. Calls are refused while they are unset.
    exotel_ws_user: str | None = None
    exotel_ws_password: SecretStr | None = None

    # Enquiry callbacks (docs/callbacks.md). "off" makes no calls at all.
    outbound_mode: Literal["off", "dev", "test", "live"] = "off"
    # The only numbers called in test mode, comma separated.
    outbound_test_numbers: str = ""
    exotel_account_sid: str | None = None
    exotel_api_key: SecretStr | None = None
    exotel_api_token: SecretStr | None = None
    exotel_api_host: str = "api.in.exotel.com"
    # The public wss:// address of /ws/telephony/exotel, without credentials.
    exotel_stream_url: str | None = None

    # Calls from the CRM (docs/crm-completion.md, section 7). Unset: there are none. The public
    # address of the gateway's /ws/browser, such as ws://localhost:8090/ws/browser.
    browser_call_url: str | None = None
    # The web origins allowed to open it, comma separated.
    web_origins: str = "http://localhost:3100"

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

    # smart_turn: a small model on this server hears whether the caller has finished, and the agent
    # then answers at once (Gemini only). An unfinished sentence gets up to turn_max_pause_ms.
    turn_detector: Literal["off", "smart_turn"] = "smart_turn"
    turn_max_pause_ms: int = 2000
    # A short "one moment" in the agent's voice, only when a lookup is slow.
    wait_sounds: bool = True
    # A quiet "hmm" while the caller tells a longer story. Off until listeners prefer it.
    listen_sounds: bool = False

    playback_lead_ms: int = 200
    barge_in_ms: int = 300
    max_call_seconds: int = 900

    # Every call is recorded, and the caller is told so in the greeting.
    record_calls: bool = True
    data_dir: str = "var"

    @field_validator("gemini_live_temperature")
    @classmethod
    def _temperature(cls, value: float) -> float:
        if not 0.0 <= value <= 2.0:
            raise ValueError("GEMINI_LIVE_TEMPERATURE must be between 0.0 and 2.0")
        return value

    @field_validator("browser_call_url")
    @classmethod
    def _browser_url(cls, value: str | None) -> str | None:
        url = (value or "").strip()
        if not url:
            return None
        parts = urlsplit(url)
        # The browser opens it as it is, and the token is never part of a URL.
        if parts.scheme not in ("ws", "wss") or not parts.hostname or "@" in parts.netloc:
            raise ValueError("BROWSER_CALL_URL must be a ws:// or wss:// address")
        if parts.query or parts.fragment:
            raise ValueError("BROWSER_CALL_URL must have no query or fragment")
        return url

    @property
    def allowed_origins(self) -> frozenset[str]:
        origins = (raw.strip().rstrip("/").lower() for raw in self.web_origins.split(","))
        return frozenset(filter(None, origins))

    @field_validator("outbound_test_numbers")
    @classmethod
    def _test_numbers(cls, value: str) -> str:
        numbers = []
        for position, raw in enumerate(filter(None, map(str.strip, value.split(","))), start=1):
            try:
                numbers.append(normalize_phone(raw))
            except DomainError:
                raise ValueError(
                    f"OUTBOUND_TEST_NUMBERS: number {position} is not a valid phone number"
                ) from None
        return ",".join(numbers)

    @property
    def test_numbers(self) -> frozenset[str]:
        return frozenset(filter(None, self.outbound_test_numbers.split(",")))


@lru_cache
def get_settings() -> Settings:
    return Settings()
