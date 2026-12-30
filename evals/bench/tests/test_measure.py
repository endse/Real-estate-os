import numpy as np
import pytest
from audio import FRAME_S, trim, wav_bytes
from ear import Ear, Utterance
from measure import clip_frames, measure

LOUD = np.full(160, 4000, dtype="<i2").tobytes()
CLIP = np.full(160, 2000, dtype="<i2").tobytes()
QUIET = bytes(320)


def ear_with(*spans: tuple[float, float, bytes]) -> Ear:
    """Agent audio arriving in one piece at each start."""
    ear = Ear()
    for start, seconds, frame in spans:
        ear.media(start, frame * round(seconds / FRAME_S))
    return ear


def said(kind="say", start=10.0, end=11.0, **more) -> Utterance:
    return Utterance(kind, "x", start=start, end=end, **more)


def run(ear: Ear, *utterances: Utterance, clips=frozenset(), end=30.0) -> dict:
    return measure(ear.agent, list(utterances), set(clips), end, ear.clears)


def test_reply_delay_from_last_voiced_frame_to_first_loud_one():
    turn = run(ear_with((11.2, 0.5, QUIET), (11.8, 1.0, LOUD)), said())["turns"][0]
    assert turn["reply_ms"] == pytest.approx(800, abs=1)
    assert turn["reply_speech_ms"] == turn["reply_ms"]
    assert turn["dead_air_ms"] == pytest.approx(800, abs=1)
    assert not turn["overlapped"] and not turn["no_reply"]


def test_clip_frames_are_ignored_for_the_speech_delay(tmp_path):
    folder = tmp_path / "services" / "backend" / "app" / "voice" / "sounds" / "hi"
    folder.mkdir(parents=True)
    samples = np.frombuffer(QUIET + CLIP, dtype="<i2")
    (folder / "hmm.wav").write_bytes(wav_bytes(samples))
    clips = clip_frames(tmp_path)
    assert clips == {CLIP}  # silent frames are not part of a clip
    turn = run(ear_with((11.3, 0.4, CLIP), (12.5, 1.0, LOUD)), said(), clips=clips)["turns"][0]
    assert turn["reply_ms"] == pytest.approx(300, abs=1)
    assert turn["reply_speech_ms"] == pytest.approx(1500, abs=1)
    assert turn["dead_air_ms"] == pytest.approx(800, abs=1)  # after the clip


def test_no_clip_folder(tmp_path):
    assert clip_frames(tmp_path) == set()


def test_no_reply_and_overlap():
    silent = run(Ear(), said(), end=19.0)["turns"][0]
    assert silent["no_reply"] and silent["reply_ms"] is None
    assert silent["dead_air_ms"] == pytest.approx(8000)
    over = run(ear_with((9.0, 4.0, LOUD)), said())["turns"][0]
    assert over["overlapped"] and over["reply_ms"] is None and not over["no_reply"]


def pause() -> Utterance:
    return said("pause", end=14.0, gap_start=11.0, part2_start=12.5)


@pytest.mark.parametrize(
    ("start", "seconds", "frame", "talked"),
    [
        (11.05, 0.1, LOUD, False),  # over before 200 ms into the gap
        (11.5, 0.5, LOUD, True),
        (12.7, 0.1, LOUD, True),  # just after the caller resumed
        (12.9, 0.5, LOUD, True),  # still over the caller's second half
        (14.1, 0.3, LOUD, False),  # after the whole sentence: an ordinary reply
        (11.5, 0.5, CLIP, False),  # the gateway's own sound does not count
    ],
)
def test_talking_into_a_pause(start, seconds, frame, talked):
    result = run(ear_with((start, seconds, frame), (14.6, 1.0, LOUD)), pause(), clips={CLIP})
    assert result["pauses"] == [{"talked_into": talked, "late_reply": False}]


def test_late_reply_after_a_pause():
    result = run(ear_with((16.5, 1.0, LOUD)), pause())
    assert result["pauses"][0]["late_reply"]


def test_clear_drops_audio_that_has_not_played():
    ear = ear_with((11.5, 3.0, LOUD))
    ear.clear(12.0)
    assert ear.play_end == 12.0
    assert max(f.t for f in ear.agent) == pytest.approx(11.98)
    ear.media(12.1, LOUD)
    assert ear.agent[-1].t == pytest.approx(12.1)  # not queued behind the dropped audio


def test_interrupt_stops_at_the_last_loud_frame():
    ear = ear_with((8.0, 6.0, LOUD))
    ear.clear(10.4)
    ear.media(13.0, LOUD * 50)
    result = run(ear, said("interrupt"))
    assert result["interrupt_stop_ms"] == [pytest.approx(400, abs=20)]
    assert result["turns"][0]["reply_ms"] == pytest.approx(2000, abs=1)


def test_interrupting_a_silent_agent_is_not_counted():
    assert run(Ear(), said("interrupt"))["interrupt_stop_ms"] == []


@pytest.mark.parametrize(
    ("spans", "expected"),
    [
        (((8.0, 8.0, LOUD),), False),
        (((8.0, 2.5, LOUD), (12.0, 2.0, LOUD)), False),  # carried on within 2 s
        (((8.0, 2.5, LOUD),), True),
        (((8.0, 2.5, LOUD), (13.0, 2.0, LOUD)), True),
    ],
)
def test_murmur(spans, expected):
    result = run(ear_with(*spans), said("murmur", start=10.0, end=10.4))
    assert result["murmurs"][0]["cut_off"] is expected
    assert result["turns"] == []


def test_talking_for():
    ear = ear_with((10.0, 2.0, LOUD), (12.3, 1.0, LOUD))
    assert ear.talking_for(13.0) == pytest.approx(3.0)
    assert ear.talking_for(14.5) == 0.0
    assert ear.last_loud_end(13.0) == pytest.approx(13.0)


def test_trim():
    assert trim(QUIET * 5 + LOUD * 2 + QUIET + LOUD + QUIET * 3) == LOUD * 2 + QUIET + LOUD
    assert trim(QUIET * 3) == b""
