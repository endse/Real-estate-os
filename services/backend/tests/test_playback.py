import base64

from fakes import FakeClock, silence, voice

from app.voice.playback import PlaybackPacer


def make(lead_ms=200):
    clock, sent = FakeClock(), []

    async def send(message):
        sent.append(message)

    return PlaybackPacer(send, "MZ1", lead_ms, clock), clock, sent


def payloads(sent):
    return [base64.b64decode(m["media"]["payload"]) for m in sent if m["event"] == "media"]


def ms(chunks):
    return sum(len(c) for c in chunks) // 16


async def test_ten_seconds_at_once_never_exceeds_the_lead_and_flush_drops_the_rest():
    pacer, clock, sent = make()
    began = clock()
    pacer.push(voice(10_000))
    for _ in range(100):
        await pacer.pump()
        assert ms(payloads(sent)) - (clock() - began) * 1000 <= 200 + 1e-3
        clock.advance(0.02)
    assert ms(payloads(sent)) >= 2000  # it does keep up with real time
    before = len(payloads(sent))
    discarded = await pacer.flush()
    assert sent[-1] == {"event": "clear", "stream_sid": "MZ1"}
    assert discarded == 10_000 - pacer.played_ms
    assert not pacer.is_playing and not pacer.is_speaking and pacer.unacked_marks == 0
    for _ in range(20):
        clock.advance(0.1)
        await pacer.pump()
    assert len(payloads(sent)) == before


async def test_messages_are_whole_frames_of_20_to_100_ms_each_followed_by_a_mark():
    pacer, clock, sent = make()
    audio = voice(600)
    for i in range(0, len(audio), 777):  # odd chunk sizes, splitting samples
        pacer.push(audio[i : i + 777])
        clock.advance(0.03)  # inside the 40 ms wait, so nothing is padded mid-stream
        await pacer.pump()
    for _ in range(10):
        clock.advance(0.1)
        await pacer.pump()
    chunks = payloads(sent)
    assert all(len(c) % 320 == 0 and 320 <= len(c) <= 1600 for c in chunks)
    assert b"".join(chunks)[: len(audio)] == audio
    assert [m["event"] for m in sent] == ["media", "mark"] * len(chunks)


async def test_partial_frame_waits_40_ms_then_is_padded():
    pacer, clock, sent = make()
    pacer.push(b"\x01\x02" * 50)
    clock.advance(0.03)
    await pacer.pump()
    assert not sent
    clock.advance(0.011)
    await pacer.pump()
    assert payloads(sent) == [b"\x01\x02" * 50 + bytes(220)]


async def test_marks_and_played_time():
    pacer, clock, sent = make()
    pacer.push(voice(100))
    await pacer.pump()
    assert pacer.unacked_marks == 1 and pacer.is_playing and pacer.played_ms == 0
    clock.advance(0.1)
    pacer.ack(sent[1]["mark"]["name"])
    assert pacer.unacked_marks == 0 and not pacer.is_playing and pacer.played_ms == 100


async def test_silent_audio_is_playing_but_not_speaking():
    pacer, _, _ = make()
    pacer.push(silence(1000))
    await pacer.pump()
    assert pacer.is_playing and not pacer.is_speaking
    pacer.push(voice(100))  # queued behind the silence
    assert pacer.is_speaking
