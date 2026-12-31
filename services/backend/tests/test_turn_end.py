import asyncio
import threading

import numpy as np
import pytest

from app.voice.turn_detector import TurnDetector, log_mel, turn_scorer
from app.voice.turn_end import TurnEnder, wait_ms
from tests.fakes import settings

FRAME = bytes(320)


async def pause(ender: TurnEnder, until_ms: int, start_ms: int = 20) -> int | None:
    """Silence after speech, frame by frame. Returns the quiet time at which the turn ended."""
    for quiet in range(start_ms, until_ms + 1, 20):
        if ender.heard(FRAME, quiet):
            return quiet
        await asyncio.sleep(0.002)
    return None


def speak(ender: TurnEnder, frames: int = 20) -> None:
    for _ in range(frames):
        assert not ender.heard(FRAME, 0)


@pytest.mark.parametrize(
    ("score", "ended_at"), [(0.95, 440), (0.6, 1000), (0.4, None), (0.01, None)]
)
async def test_the_wait_depends_on_how_finished_the_caller_sounded(score, ended_at):
    ender = TurnEnder(lambda pcm: score)
    speak(ender)
    assert await pause(ender, 1980) == ended_at
    await ender.close()


async def test_a_turn_ends_once_and_the_next_speech_opens_a_new_one():
    ender = TurnEnder(lambda pcm: 0.9)
    speak(ender)
    assert await pause(ender, 600) == 440
    assert await pause(ender, 2000, 620) is None
    speak(ender)
    assert await pause(ender, 600) == 440


async def test_going_on_after_a_pause_discards_the_old_answer():
    scores = iter([0.01, 0.9])
    heard: list[int] = []

    def score(pcm):
        heard.append(len(pcm))
        return next(scores)

    ender = TurnEnder(score)
    speak(ender)
    assert await pause(ender, 1500) is None
    speak(ender)
    assert await pause(ender, 600) == 440
    assert heard[1] > heard[0]  # the second look hears the whole sentence, pause included


@pytest.mark.parametrize(("gap_ms", "keeps"), [(800, True), (2400, False)])
async def test_the_sentence_is_kept_after_an_early_end_but_not_after_a_long_gap(gap_ms, keeps):
    heard: list[int] = []
    ender = TurnEnder(lambda pcm: heard.append(len(pcm)) or 0.95)
    speak(ender, 50)
    assert await pause(ender, gap_ms) == 440
    assert await pause(ender, gap_ms, 460) is None
    speak(ender, 5)
    assert await pause(ender, 600) == 440
    assert (heard[1] > heard[0]) is keeps


async def test_nothing_ends_before_the_caller_has_spoken():
    ender = TurnEnder(lambda pcm: 1.0)
    for _ in range(100):
        assert not ender.heard(FRAME, None)


async def test_a_slow_or_broken_detector_never_ends_a_turn(caplog):
    release = threading.Event()
    slow = TurnEnder(lambda pcm: release.wait(5) or 1.0)
    speak(slow)
    assert await pause(slow, 600) is None
    release.set()

    def broken(pcm):
        raise RuntimeError("secret detail")

    ender = TurnEnder(broken)
    speak(ender)
    assert await pause(ender, 1000) is None
    assert "RuntimeError" in caplog.text and "secret detail" not in caplog.text


def test_waits_get_longer_as_the_caller_sounds_less_finished():
    waits = [wait_ms(p) for p in (1.0, 0.9, 0.89, 0.5)]
    assert waits == [440, 440, 1000, 1000]
    assert wait_ms(0.49) is None


def test_the_bundled_model_runs_and_can_be_switched_off(tmp_path):
    assert log_mel(np.zeros(128000, np.float32)).shape == (80, 800)
    assert 0 <= TurnDetector().finished(bytes(16000)) <= 1
    assert turn_scorer(settings(tmp_path)) is not None
    assert turn_scorer(settings(tmp_path, turn_detector="off")) is None


@pytest.mark.parametrize(("failures", "ended_at"), [(1, 440), (2, 440), (3, None)])
async def test_a_failure_costs_one_pause_and_only_a_row_of_them_the_rest(failures, ended_at):
    runs = iter([True] * failures + [False] * 9)

    def score(pcm):
        if next(runs):
            raise RuntimeError
        return 0.95

    ender = TurnEnder(score)
    for _ in range(failures):
        speak(ender)
        assert await pause(ender, 600) is None
    speak(ender)
    assert await pause(ender, 600) == ended_at
