from fakes import silence, voice

from app.voice.metrics import CallMetrics


def say(metrics, at, pcm=None):
    metrics.agent_audio(voice(20) if pcm is None else pcm, at, at)


def test_reply_delay_counts_first_loud_audio_once_per_turn():
    m = CallMetrics()
    m.caller_speech_end(10.0)
    say(m, 10.2, silence(100))  # silence is not a reply
    say(m, 10.5)
    say(m, 10.52)
    say(m, 12.0)
    assert m.summary()["reply_delay_ms"] == {"count": 1, "p50": 500, "p95": 500}


def test_reply_that_started_before_the_pause_was_detected_is_counted():
    m = CallMetrics()
    say(m, 10.15)
    m.caller_speech_end(10.0)
    assert m.summary()["reply_delay_ms"]["p50"] == 150


def test_backchannel_over_the_agent_is_not_a_turn():
    m = CallMetrics()
    for i in range(50):
        say(m, 9.0 + i * 0.02)
    m.caller_speech_end(9.6)
    say(m, 12.0)
    assert m.summary()["reply_delay_ms"]["count"] == 0


def test_talk_over_only_for_quick_resume_after_a_short_pause():
    m = CallMetrics()
    m.caller_speech_end(10.0)
    say(m, 10.4)
    m.caller_speech_start(10.9)  # pause 0.9 s, 0.5 s after the agent began
    assert m.summary()["talk_overs"]["count"] == 1

    m.caller_speech_end(20.0)
    say(m, 20.4)
    m.caller_speech_start(21.2)  # 0.8 s after the agent began
    m.caller_speech_end(30.0)
    say(m, 31.2)
    m.caller_speech_start(31.6)  # the pause was 1.6 s
    assert m.summary()["talk_overs"]["count"] == 1


def test_barge_in_and_tool_percentiles():
    m = CallMetrics()
    m.barge_in(1.0, 1.3)
    for value in (10, 20, 30):
        m.tool(value)
    summary = m.summary()
    assert summary["barge_in_stop_ms"]["p50"] == 300
    assert summary["tool_ms"] == {"count": 3, "p50": 20, "p95": 29}
