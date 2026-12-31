"""Detects when the caller starts and stops speaking."""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
import webrtcvad

from app.voice.providers.base import FRAME_BYTES, FRAME_MS, SAMPLE_RATE

AGGRESSIVENESS = 2
WINDOW_FRAMES = 5
START_VOICED_FRAMES = 3
END_UNVOICED_FRAMES = 200 // FRAME_MS
# webrtcvad keeps saying "speech" for about 120 ms after speech stops, which would shorten every
# measured reply delay by that much. Frames this quiet (int16 RMS) are never counted as voiced.
MIN_VOICE_RMS = 150.0


def _rms(frame: bytes) -> float:
    return float(np.sqrt(np.mean(np.frombuffer(frame, dtype="<i2").astype(np.float64) ** 2)))


@dataclass(frozen=True)
class SpeechStart:
    at: float  # arrival of the first voiced frame


@dataclass(frozen=True)
class SpeechEnd:
    at: float  # arrival of the last voiced frame, not the time of detection


class CallerVad:
    def __init__(self, is_speech: Callable[[bytes], bool] | None = None) -> None:
        if is_speech is None:
            vad = webrtcvad.Vad(AGGRESSIVENESS)

            def is_speech(frame: bytes) -> bool:
                # Always feed webrtcvad, so that it keeps adapting to the line noise.
                return vad.is_speech(frame, SAMPLE_RATE) and _rms(frame) >= MIN_VOICE_RMS

        self._is_speech = is_speech
        self._buffer = bytearray()
        self._window: deque[tuple[bool, int, float]] = deque(maxlen=WINDOW_FRAMES)
        self._index = 0
        self._speaking = False
        self._first = 0
        self._last = 0
        self._last_at = 0.0

    @property
    def speaking(self) -> bool:
        return self._speaking

    @property
    def speech_ms(self) -> int:
        """Length of the current utterance up to its last voiced frame."""
        return (self._last - self._first + 1) * FRAME_MS if self._speaking else 0

    @property
    def quiet_ms(self) -> int | None:
        """Time since the last voiced frame of speech. None before the caller first speaks."""
        return (self._index - self._last) * FRAME_MS if self._last else None

    def process(self, pcm: bytes, now: float) -> list[SpeechStart | SpeechEnd]:
        self._buffer += pcm
        events: list[SpeechStart | SpeechEnd] = []
        while len(self._buffer) >= FRAME_BYTES:
            frame = bytes(self._buffer[:FRAME_BYTES])
            del self._buffer[:FRAME_BYTES]
            later = len(self._buffer) // FRAME_BYTES
            event = self._frame(frame, now - later * FRAME_MS / 1000)
            if event:
                events.append(event)
        return events

    def _frame(self, frame: bytes, at: float) -> SpeechStart | SpeechEnd | None:
        voiced = self._is_speech(frame)
        self._index += 1
        if self._speaking:
            if voiced:
                self._last, self._last_at = self._index, at
            elif self._index - self._last >= END_UNVOICED_FRAMES:
                self._speaking = False
                self._window.clear()
                return SpeechEnd(self._last_at)
            return None
        self._window.append((voiced, self._index, at))
        hits = [(index, when) for is_voiced, index, when in self._window if is_voiced]
        if len(hits) < START_VOICED_FRAMES:
            return None
        self._speaking = True
        self._first = hits[0][0]
        self._last, self._last_at = hits[-1]
        return SpeechStart(hits[0][1])
