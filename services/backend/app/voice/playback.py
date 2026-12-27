"""Sends model audio to Exotel only slightly ahead of real time, so it can be cut off."""

import asyncio
import time
from collections.abc import Awaitable, Callable

from app.voice import exotel
from app.voice.metrics import is_loud
from app.voice.providers.base import FRAME_BYTES, FRAME_MS

MAX_MESSAGE_FRAMES = 5  # 100 ms
PARTIAL_WAIT_S = 0.04
SPEAKING_HANGOVER_S = 0.3  # bridges the short gaps between words
_EPS = 1e-6

# (pcm, time sent, estimated time it starts playing)
AudioCallback = Callable[[bytes, float, float], None]


class PlaybackPacer:
    def __init__(
        self,
        send: Callable[[dict], Awaitable[None]],
        stream_sid: str,
        lead_ms: int = 200,
        clock: Callable[[], float] = time.monotonic,
        on_audio: AudioCallback | None = None,
    ) -> None:
        self._send = send
        self._stream_sid = stream_sid
        self._lead_ms = max(lead_ms, FRAME_MS)
        self._clock = clock
        self._on_audio = on_audio
        self._lock = asyncio.Lock()
        self._buffer = bytearray()
        self._loud_bytes = 0  # buffer prefix that ends with the last loud audio
        self._last_push = 0.0
        self._play_end = 0.0
        self._loud_until = float("-inf")
        self._sent_ms = 0.0
        self._discarded_ms = 0.0
        self._marks: set[str] = set()
        self._mark_count = 0

    def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        loud = any(is_loud(pcm[i : i + FRAME_BYTES]) for i in range(0, len(pcm), FRAME_BYTES))
        self._buffer += pcm
        if loud:
            self._loud_bytes = len(self._buffer)
        self._last_push = self._clock()

    def _ahead_ms(self, now: float) -> float:
        return max(0.0, self._play_end - now) * 1000

    async def pump(self) -> None:
        """Send everything that fits inside the lead right now."""
        async with self._lock:
            while self._buffer:
                now = self._clock()
                room_ms = self._lead_ms - self._ahead_ms(now)
                if room_ms < FRAME_MS - _EPS:
                    return
                if len(self._buffer) < FRAME_BYTES:
                    if now - self._last_push < PARTIAL_WAIT_S - _EPS or len(self._buffer) < 2:
                        return
                    await self._pad_and_emit(now)
                    continue
                frames = min(
                    len(self._buffer) // FRAME_BYTES,
                    MAX_MESSAGE_FRAMES,
                    int(self._lead_ms // FRAME_MS),
                )
                if room_ms < frames * FRAME_MS - _EPS:
                    return
                size = frames * FRAME_BYTES
                chunk = bytes(self._buffer[:size])
                del self._buffer[:size]
                await self._emit(chunk, size, now)

    async def _pad_and_emit(self, now: float) -> None:
        # An odd trailing byte is half a sample: keep it so later audio stays aligned.
        even = len(self._buffer) & ~1
        chunk = bytes(self._buffer[:even]).ljust(FRAME_BYTES, b"\0")
        del self._buffer[:even]
        await self._emit(chunk, even, now)

    async def _emit(self, chunk: bytes, consumed: int, now: float) -> None:
        self._loud_bytes = max(0, self._loud_bytes - consumed)
        start = max(self._play_end, now)
        for offset in range(0, len(chunk), FRAME_BYTES):
            if is_loud(chunk[offset : offset + FRAME_BYTES]):
                self._loud_until = start + (offset // FRAME_BYTES + 1) * FRAME_MS / 1000
        duration_ms = len(chunk) // FRAME_BYTES * FRAME_MS
        self._play_end = start + duration_ms / 1000
        self._sent_ms += duration_ms
        self._mark_count += 1
        name = f"m{self._mark_count}"
        self._marks.add(name)
        await self._send(exotel.media_message(self._stream_sid, chunk))
        if self._on_audio:
            self._on_audio(chunk, now, start)
        await self._send(exotel.mark_message(self._stream_sid, name))

    async def flush(self) -> int:
        """Drop all unheard audio. Returns how many ms of it there were."""
        async with self._lock:
            now = self._clock()
            unplayed_ms = self._ahead_ms(now)
            queued_ms = len(self._buffer) / FRAME_BYTES * FRAME_MS
            self._buffer.clear()
            self._loud_bytes = 0
            self._discarded_ms += unplayed_ms
            self._play_end = now
            self._loud_until = float("-inf")
            self._marks.clear()  # Exotel never echoes discarded marks
            await self._send(exotel.clear_message(self._stream_sid))
            return round(unplayed_ms + queued_ms)

    def ack(self, name: str) -> None:
        self._marks.discard(name)

    @property
    def unacked_marks(self) -> int:
        return len(self._marks)

    @property
    def is_playing(self) -> bool:
        """Any audio, silent or not, is still queued or playing."""
        return bool(self._buffer) or self._play_end > self._clock()

    @property
    def is_speaking(self) -> bool:
        """The caller can hear the agent: audio above the loudness threshold."""
        return self._loud_bytes > 0 or self._clock() < self._loud_until + SPEAKING_HANGOVER_S

    @property
    def played_ms(self) -> int:
        return round(self._sent_ms - self._discarded_ms - self._ahead_ms(self._clock()))
