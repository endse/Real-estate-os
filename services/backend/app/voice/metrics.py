"""Per-call latency and turn-taking measurements, taken on our side of the network."""

import numpy as np

from app.voice.providers.base import FRAME_BYTES, FRAME_MS

LOUD_RMS = 300.0  # int16 units; quieter audio counts as silence
AGENT_GAP_S = 0.3  # a longer quiet gap means the next loud audio is a new start
TALK_OVER_RESUME_S = 0.7
TALK_OVER_PAUSE_S = 1.5


def is_loud(pcm: bytes) -> bool:
    samples = np.frombuffer(pcm, dtype="<i2", count=len(pcm) // 2).astype(np.float64)
    return samples.size > 0 and float(np.sqrt(np.mean(samples**2))) > LOUD_RMS


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "p50": None, "p95": None}
    p50, p95 = np.percentile(values, [50, 95])
    return {"count": len(values), "p50": round(float(p50)), "p95": round(float(p95))}


class CallMetrics:
    def __init__(self) -> None:
        self.started_at: float | None = None
        self._first_audio_ms: float | None = None  # how long the caller waits after pickup
        self._reply_ms: list[float] = []
        self._barge_ms: list[float] = []
        self._tool_ms: list[float] = []
        self._decide_ms: list[float] = []  # caller stopped -> we told the model to answer
        self._model_ms: list[float] = []  # told to answer -> its first audio
        self._decided_at: float | None = None
        self._counts: dict[str, int] = {}
        self._talk_overs = 0
        self._agent_starts = 0
        self._recent_starts: list[float] = []  # send times of recent agent speech starts
        self._agent_end = float("-inf")  # playback end of the latest loud audio
        self._caller_end: float | None = None
        self._awaiting_reply: float | None = None

    def agent_audio(self, pcm: bytes, sent_at: float, play_at: float) -> None:
        for offset in range(0, len(pcm), FRAME_BYTES):
            if not is_loud(pcm[offset : offset + FRAME_BYTES]):
                continue
            begins = play_at + offset // FRAME_BYTES * FRAME_MS / 1000
            if begins - self._agent_end > AGENT_GAP_S:
                self._agent_starts += 1
                if self._first_audio_ms is None and self.started_at is not None:
                    self._first_audio_ms = (sent_at - self.started_at) * 1000
                self._recent_starts = [*self._recent_starts[-7:], sent_at]
                self._reply(sent_at)
            elif self._awaiting_reply is not None:
                self._reply(sent_at)
            self._agent_end = begins + FRAME_MS / 1000

    def turn_decided(self, at: float, quiet_ms: int) -> None:
        self._decide_ms.append(float(quiet_ms))
        self._decided_at = at

    def model_audio(self, at: float) -> None:
        if self._decided_at is not None:
            self._model_ms.append((at - self._decided_at) * 1000)
            self._decided_at = None

    def count(self, what: str) -> None:
        self._counts[what] = self._counts.get(what, 0) + 1

    def _reply(self, sent_at: float) -> None:
        if self._awaiting_reply is not None:
            self._reply_ms.append(max(0.0, sent_at - self._awaiting_reply) * 1000)
            self._awaiting_reply = None

    def agent_flushed(self, at: float) -> None:
        self._agent_end = min(self._agent_end, at)

    def caller_speech_start(self, at: float) -> None:
        end = self._caller_end
        if end is not None and at - end < TALK_OVER_PAUSE_S:
            if any(end <= s <= at and at - s <= TALK_OVER_RESUME_S for s in self._recent_starts):
                self._talk_overs += 1
        self._awaiting_reply = None
        self._decided_at = None

    def caller_speech_end(self, at: float) -> None:
        """`at` is the last voiced frame, so this may arrive after the reply has started."""
        self._caller_end = at
        replied = [s for s in self._recent_starts if s >= at]
        if replied:
            self._reply_ms.append((replied[0] - at) * 1000)
            self._awaiting_reply = None
        elif self._agent_end > at:
            self._awaiting_reply = None  # said over the agent: nothing to reply to
        else:
            self._awaiting_reply = at

    def barge_in(self, speech_start: float, cleared_at: float) -> None:
        self._barge_ms.append((cleared_at - speech_start) * 1000)

    def tool(self, duration_ms: float) -> None:
        self._tool_ms.append(duration_ms)

    def summary(self) -> dict:
        first = self._first_audio_ms
        return {
            "first_audio_ms": None if first is None else round(first),
            "reply_delay_ms": _stats(self._reply_ms),
            "barge_in_stop_ms": _stats(self._barge_ms),
            "talk_overs": {"count": self._talk_overs, "agent_starts": self._agent_starts},
            "tool_ms": _stats(self._tool_ms),
            "turn_decide_ms": _stats(self._decide_ms),
            "model_ms": _stats(self._model_ms),
            "counts": dict(self._counts),
        }
