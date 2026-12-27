"""One JSON file per call, plus a stereo recording unless recording is switched off."""

import asyncio
import json
import re
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.voice.exotel import Start, mask_number
from app.voice.providers.base import SAMPLE_RATE

# Ten or more digits, allowing spaces, dots or hyphens: a phone number said or typed.
_PHONE = re.compile(r"\+?\d(?:[ .\-]?\d){9,}")


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return _PHONE.sub(lambda m: mask_number(m.group()) or "", value)
    if isinstance(value, dict):
        return {redact(k): redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, int) and not isinstance(value, bool) and value >= 6_000_000_000:
        return mask_number(str(value))  # an Indian mobile number, not a price
    return value


class Recorder:
    """Caller on the left, agent on the right, both on one timeline starting at t0."""

    def __init__(self, t0: float) -> None:
        self._t0 = t0
        self._caller = bytearray()
        self._agent = bytearray()

    def _offset(self, at: float) -> int:
        return max(0, round((at - self._t0) * SAMPLE_RATE)) * 2

    @staticmethod
    def _place(track: bytearray, offset: int, pcm: bytes) -> None:
        if offset > len(track):
            track.extend(bytes(offset - len(track)))
        track[offset : offset + len(pcm)] = pcm

    def caller(self, pcm: bytes, arrived_at: float) -> None:
        pcm = pcm[: len(pcm) & ~1]
        offset = max(len(self._caller), self._offset(arrived_at) - len(pcm))
        self._place(self._caller, offset, pcm)

    def agent(self, pcm: bytes, play_at: float) -> None:
        self._place(self._agent, self._offset(play_at), pcm)

    def trim_agent(self, at: float) -> None:
        del self._agent[self._offset(at) :]

    def write(self, path: Path) -> None:
        length = max(len(self._caller), len(self._agent))
        stereo = np.zeros((length // 2, 2), dtype="<i2")
        for column, track in enumerate((self._caller, self._agent)):
            samples = np.frombuffer(bytes(track), dtype="<i2")
            stereo[: samples.size, column] = samples
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as out:
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            out.writeframes(stereo.tobytes())


class CallLog:
    def __init__(
        self, start: Start, provider: str, model: str, data_dir: str, call_id: str | None = None
    ) -> None:
        self.call_id = call_id or uuid.uuid4().hex
        self._dir = Path(data_dir)
        self._started = datetime.now(UTC)
        self._turns: list[tuple[str, list[str], int | None]] = []
        self.tool_calls: list[dict] = []
        self.errors: list[str] = []
        self.interruptions: list[float] = []  # seconds into the call
        self.usage: dict | None = None
        self._header = {
            "call_id": self.call_id,
            "stream_sid": start.stream_sid,
            "call_sid": start.call_sid,
            "account_sid": start.account_sid,
            "from": mask_number(start.from_number),
            "to": mask_number(start.to_number),
            "provider": provider,
            "model": model,
        }

    def transcript(self, speaker: str, text: str, at_ms: int | None = None) -> None:
        """`at_ms` is how far into the call this fragment arrived; a turn keeps its first."""
        if not self._turns or self._turns[-1][0] != speaker:
            self._turns.append((speaker, [], at_ms))
        self._turns[-1][1].append(text)

    def turns(self) -> list[tuple[str, str, int | None]]:
        """(speaker, text, start in ms), unredacted: for the database only."""
        return [(speaker, "".join(parts), start) for speaker, parts, start in self._turns]

    def _name(self) -> str:
        return f"{self._started:%Y%m%dT%H%M%S}-{self.call_id}"

    async def write_recording(self, recorder: Recorder, relative: str) -> None:
        """`relative` to the data directory, and built only from values the backend made."""
        await asyncio.to_thread(recorder.write, self._dir / relative)

    async def write(
        self,
        end_reason: str,
        metrics: dict,
        recorder: Recorder | None,
        recording: str | None = None,
    ) -> Path:
        """`recording` names a file already written; `recorder` is one still to be written."""
        ended = datetime.now(UTC)
        name = self._name()
        record = {
            **self._header,
            "started_at": self._started.isoformat(),
            "ended_at": ended.isoformat(),
            "duration_s": round((ended - self._started).total_seconds(), 3),
            "end_reason": end_reason,
            "transcript": [
                {"speaker": speaker, "text": redact(text)} for speaker, text, _ in self.turns()
            ],
            "tool_calls": redact(self.tool_calls),
            "errors": redact(self.errors),
            "interruptions_at_s": self.interruptions,
            "metrics": metrics,
            "usage": self.usage,
            "recording": f"{name}.wav" if recorder else recording,
        }
        return await asyncio.to_thread(self._write, name, record, recorder)

    def _write(self, name: str, record: dict, recorder: Recorder | None) -> Path:
        path = self._dir / "calls" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        if recorder:
            recorder.write(self._dir / "recordings" / f"{name}.wav")
        return path
