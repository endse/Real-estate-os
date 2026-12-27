from fakes import frames, silence, voice

from app.voice.vad import CallerVad, SpeechEnd, SpeechStart


def feed(vad, pcm, start=0.0):
    events = []
    for index, frame in enumerate(frames(pcm)):
        events += vad.process(frame, start + index * 0.02)
    return events


def scripted():
    return CallerVad(is_speech=lambda frame: frame[0] == 1)


V, U = b"\x01" * 320, bytes(320)


def test_start_needs_three_voiced_of_five():
    assert feed(scripted(), V + U + V + U + U + U + V) == []
    assert feed(scripted(), V + U + V + U + V) == [SpeechStart(0.0)]


def test_end_after_200_ms_unvoiced_is_stamped_at_last_voiced_frame():
    vad = scripted()
    events = feed(vad, V * 10 + U * 9)
    assert events == [SpeechStart(0.0)] and vad.speech_ms == 200
    assert vad.process(U, 0.38) == [SpeechEnd(0.18)]
    assert vad.speech_ms == 0 and not vad.speaking


def test_short_pause_does_not_end_speech():
    vad = scripted()
    assert feed(vad, V * 5 + U * 9 + V * 2) == [SpeechStart(0.0)]
    assert vad.speech_ms == 320


def test_real_webrtcvad_does_not_stretch_speech_into_silence():
    vad = CallerVad()
    events = feed(vad, silence(400) + voice(400) + silence(600))
    assert [type(e) for e in events] == [SpeechStart, SpeechEnd]
    assert abs(events[0].at - 0.40) <= 0.04
    assert abs(events[1].at - 0.78) <= 0.021
