"""Build the voice provider chosen in settings."""

from pydantic import SecretStr

from app.settings import Settings
from app.voice.providers.base import VoiceProvider
from app.voice.providers.gemini_live import GeminiLiveProvider
from app.voice.providers.gpt_live import GptLiveProvider
from app.voice.turn_detector import turn_scorer


def _require(key: SecretStr | None, env_var: str) -> str:
    value = key.get_secret_value().strip() if key else ""
    if not value:
        raise ValueError(f"{env_var} is not set; the selected voice provider needs it")
    return value


def create_provider(settings: Settings) -> VoiceProvider:
    """A new, unconnected provider. Each call session needs its own."""
    if settings.voice_provider == "gemini_live":
        ends_turns = turn_scorer(settings) is not None
        return GeminiLiveProvider(
            _require(settings.gemini_api_key, "GEMINI_API_KEY"),
            model=settings.gemini_live_model,
            voice=settings.gemini_live_voice,
            language=settings.gemini_live_language,
            silence_ms=(
                settings.turn_max_pause_ms if ends_turns else settings.gemini_live_silence_ms
            ),
            start_sensitivity=settings.gemini_live_start_sensitivity,
            end_sensitivity=settings.gemini_live_end_sensitivity,
            temperature=settings.gemini_live_temperature,
        )
    return GptLiveProvider(
        _require(settings.openai_api_key, "OPENAI_API_KEY"),
        model=settings.gpt_live_model,
        voice=settings.gpt_live_voice,
        speech_eagerness=settings.gpt_live_speech_eagerness,
        backend_model=settings.gpt_live_backend_model,
    )
