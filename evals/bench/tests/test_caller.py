import numpy as np
import pytest
from audio import FRAME_S
from caller import quiet_needed, turn_over
from ear import Ear, Utterance

LOUD = np.full(160, 4000, dtype="<i2").tobytes()


def utterance(kind: str, lookup: bool = False) -> Utterance:
    return Utterance(kind, "x", lookup)


@pytest.mark.parametrize(
    ("said", "quiet_s"),
    [
        ([], 0.7),
        ([utterance("say")], 0.7),
        ([utterance("say", True)], 2.5),
        ([utterance("pause", True)], 2.5),
        ([utterance("say", True), utterance("murmur")], 2.5),
        ([utterance("say", True), utterance("say")], 0.7),
    ],
)
def test_a_search_needs_a_longer_quiet(said, quiet_s):
    assert quiet_needed(said) == quiet_s


def test_the_caller_does_not_talk_over_the_search_after_a_filler():
    ear = Ear()
    ear.media(11.0, LOUD * round(0.8 / FRAME_S))  # "one second", over at 11.8
    searching, lookup = 13.5, quiet_needed([utterance("say", True)])
    assert turn_over(ear, searching, 10.0, quiet_needed([utterance("say")]))
    assert not turn_over(ear, searching, 10.0, lookup)
    assert turn_over(ear, 11.8 + 2.51, 10.0, lookup)


def test_a_silent_agent_is_waited_for_eight_seconds():
    assert not turn_over(Ear(), 17.9, 10.0, 2.5)
    assert turn_over(Ear(), 18.0, 10.0, 2.5)


def test_audio_still_to_be_played_is_not_quiet():
    ear = Ear()
    ear.media(11.0, LOUD * 5)
    ear.media(13.0, LOUD * 5)
    assert not turn_over(ear, 12.5, 10.0, 0.7)
