"""Short clips in the agent's own voice, played by the gateway and never sent to the model.

`wait`: "one moment", only when a lookup is slow. `listen`: a quiet sound while the caller tells a
longer story. Made by `python -m app.voice.make_sounds`; 8 kHz mono PCM16.
"""

import random
import re
import wave
from functools import lru_cache
from pathlib import Path
from typing import Literal

from app.settings import Settings
from app.voice.providers.base import FRAME_BYTES, SAMPLE_RATE

SOUNDS_DIR = Path(__file__).parent / "sounds"
Kind = Literal["wait", "listen"]
Language = Literal["hi", "en"]

_DEVANAGARI = re.compile(r"[\u0900-\u097F]")
_HINDI_WORDS = re.compile(
    r"\b(?:hai|hain|haan|nahi|nahin|mein|mera|meri|mujhe|mai|kya|ka|ki|ke|ko|se|aap|aur|bhi"
    r"|chahiye|chahie|kitna|kitne|kab|kahan|kal|abhi|theek|thik|achha|accha|bolo|boliye|batao"
    r"|bataiye|dekhna|karna|raha|rahi|rahe|wala|tak|matlab)\b",
    re.IGNORECASE,
)
_WORD = re.compile(r"[A-Za-z']+")


def language_of(text: str) -> Language | None:
    """Of the caller's words. None if there are too few to tell."""
    if _DEVANAGARI.search(text) or _HINDI_WORDS.search(text):
        return "hi"
    return "en" if len(_WORD.findall(text)) >= 4 else None


@lru_cache(maxsize=1)
def _voice() -> str:
    """The Gemini voice that the clips were recorded in."""
    return (SOUNDS_DIR / "voice.txt").read_text(encoding="utf-8").strip()


def clips_fit(settings: Settings) -> bool:
    """The clips are in the voice of the agent. Another voice cutting in is worse than silence."""
    return settings.voice_provider == "gemini_live" and settings.gemini_live_voice == _voice()


@lru_cache(maxsize=1)
def _load() -> dict[tuple[str, str], tuple[bytes, ...]]:
    clips: dict[tuple[str, str], list[bytes]] = {}
    for path in sorted(SOUNDS_DIR.glob("*/*/*.wav")):
        with wave.open(str(path), "rb") as clip:
            if (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) != (
                SAMPLE_RATE, 1, 2,
            ):  # fmt: skip
                raise ValueError(f"{path.name} must be 8 kHz mono PCM16")
            pcm = clip.readframes(clip.getnframes())
        pcm += bytes(-len(pcm) % FRAME_BYTES)
        clips.setdefault((path.parent.parent.name, path.parent.name), []).append(pcm)
    return {key: tuple(found) for key, found in clips.items()}


class SoundPicker:
    """One per call. Never the same clip twice in a row."""

    def __init__(self, clips: dict | None = None, rng: random.Random | None = None) -> None:
        self._clips = _load() if clips is None else clips
        self._rng = rng or random.Random()
        self._last: dict[tuple[str, str], bytes] = {}

    def pick(self, kind: Kind, language: Language) -> bytes | None:
        key = (kind, language)
        clips = self._clips.get(key, ())
        choices = [c for c in clips if c != self._last.get(key)] or list(clips)
        if not choices:
            return None
        self._last[key] = self._rng.choice(choices)
        return self._last[key]
