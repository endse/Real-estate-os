"""Decides when the caller has finished, so that the agent can answer without a long silence.

The vendor waits for a fixed silence. That is slow after a finished sentence, and still too short
after "mera budget..." . Here the wait depends on how finished the caller sounded. The vendor's own
silence limit stays as the longest wait and as the fallback if this never answers.
"""

import asyncio
import logging
from collections.abc import Callable

from app.voice.providers.base import FRAME_MS, SAMPLE_RATE

logger = logging.getLogger(__name__)

CHECK_AFTER_MS = 100  # a shorter gap is only the space between two words
PRE_ROLL_MS = 300
MAX_AUDIO_MS = 8000
NEW_TURN_MS = 2000  # speech after a shorter gap continues the sentence, even if the turn was ended
MAX_FAILURES = 3  # in a row, then the detector is left alone for the rest of the call
# (at least this likely to be finished, wait this long). Below the last one: the vendor's limit.
# Chosen on the Hindi part of pipecat-ai/smart-turn-data-v3.1-test at 8 kHz: 87% of finished turns
# and 6% of unfinished ones score 0.9 or more, 96% and 17% score 0.5. The waits favour patience:
# a turn ended between two clauses gets an answer to half a sentence, often without the search. At
# 240 ms that happened in 31 of the 77 whole lines in evals/bench/audio, at 440 ms in 9.
WAITS = ((0.9, 440), (0.5, 1000))


def _size(ms: int) -> int:
    return ms * SAMPLE_RATE // 1000 * 2


def wait_ms(finished: float) -> int | None:
    return next((wait for least, wait in WAITS if finished >= least), None)


class TurnEnder:
    """Feed it all caller audio, in order. `score` may be slow: it runs in a thread."""

    def __init__(self, score: Callable[[bytes], float]) -> None:
        self._score = score
        self._audio = bytearray()
        self._open = False  # the caller has said something the agent was not yet asked to answer
        self._task: asyncio.Task | None = None
        self._failures = 0
        self.finished: float | None = None
        """How finished the caller sounded at the current pause. None until it is known."""

    def heard(self, pcm: bytes, quiet_ms: int | None) -> bool:
        """`quiet_ms` is the time since the last voiced frame. True once, when the turn is over."""
        self._audio += pcm
        if quiet_ms is None or quiet_ms >= NEW_TURN_MS:
            self._open = False
            del self._audio[: -_size(PRE_ROLL_MS)]
            return False
        if quiet_ms < CHECK_AFTER_MS:
            if quiet_ms < FRAME_MS:
                self._open = True
            self._forget()
        del self._audio[: -_size(MAX_AUDIO_MS)]
        if not self._open or quiet_ms < CHECK_AFTER_MS or self._failures >= MAX_FAILURES:
            return False
        if self._task is None:
            self._task = asyncio.create_task(self._ask(bytes(self._audio)), name="turn-end")
        if self.finished is None:
            return False
        wait = wait_ms(self.finished)
        if wait is None or quiet_ms < wait:
            return False
        self._open = False
        return True

    def _forget(self) -> None:
        if self._task is not None:
            self._task.cancel()
        self._task = None
        self.finished = None

    async def _ask(self, audio: bytes) -> None:
        try:
            self.finished = await asyncio.to_thread(self._score, audio)
            self._failures = 0
        except Exception as exc:
            self._failures += 1  # the vendor's own limit still ends this turn
            logger.error("turn detector failed (%s)", type(exc).__name__)

    async def close(self) -> None:
        task = self._task
        self._forget()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
