import asyncio
import json
import wave

import numpy as np
import pytest
from fakes import (
    CALLED,
    CALLER,
    FakeClock,
    FakeProvider,
    FakeWebSocket,
    frames,
    media_in,
    settings,
    silence,
    start_message,
    voice,
)

from app.tools.registry import ToolRegistry
from app.voice.providers import base
from app.voice.providers.errors import ProviderConnectError
from app.voice.session import CallSession
from app.voice.sounds import SoundPicker


async def settle():
    for _ in range(3):
        await asyncio.sleep(0.012)


class Call:
    def __init__(self, tmp_path, provider=None, tools=None, session_args=None, **overrides):
        self.dir = tmp_path
        self.clock = FakeClock()
        self.ws = FakeWebSocket()
        self.provider = provider or FakeProvider()
        self.session = CallSession(
            self.ws,
            start_message(),
            self.provider,
            tools or ToolRegistry(),
            settings(tmp_path, **overrides),
            clock=self.clock,
            **(session_args or {}),
        )

    async def __aenter__(self):
        self.task = asyncio.create_task(self.session.run())
        await settle()
        return self

    async def __aexit__(self, *exc):
        if not self.task.done():
            self.ws.disconnect()
            await self.end()

    async def caller(self, pcm):
        for frame in frames(pcm):
            self.clock.advance(0.02)
            self.ws.put(media_in(frame))
            for _ in range(5):  # let the reader take the frame
                await asyncio.sleep(0)
            assert self.ws.inbox.empty()
            await self.session.pacer.pump()  # what the ticker does in a real call

    async def agent(self, event):
        self.provider.emit(event)
        await settle()

    async def end(self):
        return await asyncio.wait_for(self.task, 2)

    def log(self):
        (path,) = (self.dir / "calls").glob("*.json")
        return json.loads(path.read_text(encoding="utf-8"))


async def assert_clean(call, reason):
    assert await call.end() == reason
    assert call.log()["end_reason"] == reason
    assert call.provider.closed and call.ws.closed
    assert asyncio.all_tasks() == {asyncio.current_task()}


async def test_audio_is_forwarded_including_silence_and_transcripts_are_merged(tmp_path, caplog):
    caplog.set_level("DEBUG")
    async with Call(tmp_path) as call:
        await call.caller(silence(60))
        for speaker, text in [
            ("caller", "mera num"),
            ("caller", "ber 98123 45678 hai"),
            ("agent", "ji"),
            ("agent", ", sava crore 12500000"),
        ]:
            await call.agent(base.Transcript(speaker, text))
        call.ws.put({"event": "stop", "stop": {"reason": "callended"}})
        await assert_clean(call, "caller_hangup")
    assert call.provider.audio == [bytes(320)] * 3
    log = call.log()
    assert [t["speaker"] for t in log["transcript"]] == ["caller", "agent"]
    assert log["transcript"][0]["text"] == "mera number ******5678 hai"
    assert log["transcript"][1]["text"] == "ji, sava crore 12500000"
    assert log["from"] == "******5678" and log["provider"] == "fake"
    assert log["usage"] == {"tokens": 7}
    assert not call.ws.events("stop")
    everything = json.dumps(log) + caplog.text
    for secret in (CALLER, CALLER[3:], CALLED, "98123 45678"):
        assert secret not in everything


@pytest.mark.parametrize("speech_ms,clears", [(200, 0), (400, 1), (1000, 1)])
async def test_barge_in_needs_sustained_speech_and_flushes_once(tmp_path, speech_ms, clears):
    async with Call(tmp_path) as call:
        await call.agent(base.AudioOut(voice(5000)))
        await call.caller(voice(speech_ms) + silence(300))
        assert len(call.ws.events("clear")) == clears
    stats = call.log()["metrics"]["barge_in_stop_ms"]
    assert stats["count"] == clears
    if clears:
        assert 250 <= stats["p50"] <= 360


async def test_silent_agent_audio_is_not_interrupted(tmp_path):
    async with Call(tmp_path) as call:
        await call.agent(base.AudioOut(silence(5000)))
        await call.caller(voice(600))
        assert not call.ws.events("clear")


async def test_late_old_audio_is_dropped_while_the_caller_keeps_talking(tmp_path):
    async with Call(tmp_path) as call:
        await call.agent(base.AudioOut(voice(2000)))
        await call.caller(voice(500))
        sent = len(call.ws.events("media"))
        await call.agent(base.AudioOut(voice(500)))
        assert len(call.ws.events("media")) == sent
        await call.caller(silence(300))
        await call.agent(base.AudioOut(voice(100)))
        assert len(call.ws.events("media")) == sent + 1


async def test_interrupting_provider_flushes_only_on_its_event(tmp_path):
    async with Call(tmp_path, FakeProvider(emits_interrupted=True)) as call:
        await call.agent(base.AudioOut(voice(5000)))
        await call.caller(voice(600))
        assert not call.ws.events("clear")
        await call.agent(base.Interrupted())
        assert len(call.ws.events("clear")) == 1
    assert call.log()["metrics"]["barge_in_stop_ms"]["count"] == 1


async def test_reply_delay_is_measured_from_last_voiced_frame(tmp_path):
    async with Call(tmp_path) as call:
        await call.caller(voice(400) + silence(500))
        await call.agent(base.AudioOut(voice(100)))
    assert 490 <= call.log()["metrics"]["reply_delay_ms"]["p50"] <= 520


async def test_tool_runs_and_returns_its_result(tmp_path):
    async with Call(tmp_path) as call:
        await call.agent(base.ToolCall("c1", "search_properties", {"city": "Pune"}))
        assert call.provider.results[0][0] == "c1"
        assert call.provider.results[0][1]["results"]
    assert call.log()["tool_calls"][0]["name"] == "search_properties"
    assert call.log()["metrics"]["tool_ms"]["count"] == 1


class SlowTools(ToolRegistry):
    async def execute(self, name, args, tool_call_id=None):
        await asyncio.sleep(30)


async def test_a_booking_that_times_out_is_reported_as_unconfirmed(tmp_path):
    async with Call(tmp_path, tools=SlowTools(), session_args={"tool_timeout_s": 0.05}) as call:
        await call.agent(base.ToolCall("c1", "book_visit", {}))
        await asyncio.sleep(0.1)
        result = call.provider.results[0][1]
    assert result["code"] == "not_confirmed" and "booked" not in result
    assert "do not say it failed" in result["error"]


async def test_each_turn_keeps_the_time_it_started(tmp_path):
    saved = []

    async def save(end_reason, metrics, usage, turns, recording):
        saved.append((end_reason, metrics, turns))

    async with Call(tmp_path, session_args={"save": save}) as call:
        call.clock.advance(1.5)
        await call.agent(base.Transcript("agent", "Nam"))
        call.clock.advance(1)
        await call.agent(base.Transcript("agent", "aste"))
        await call.caller(voice(500))
        await call.agent(base.Transcript("caller", "98123 45678"))
    [(reason, metrics, turns)] = saved
    assert turns == [("agent", "Namaste", 1500), ("caller", "98123 45678", 3000)]
    assert reason == "caller_hangup" and metrics["errors"] == []
    assert metrics["interruptions_at_s"] == [] and "tool_ms" in metrics
    assert not (tmp_path / "calls").exists()


async def test_words_the_model_imagined_on_a_silent_line_are_not_acted_on(tmp_path):
    async def act(call, call_id, name):
        await call.agent(base.ToolCall(call_id, name, {"city": "Pune"}))
        return dict(call.provider.results)[call_id]

    async with Call(tmp_path) as call:
        await call.caller(voice(500) + silence(400))
        call.clock.advance(3)  # transcripts trail the speech
        await call.agent(base.Transcript("caller", "Hello"))
        assert "results" in await act(call, "c1", "search_properties")
        call.clock.advance(6)
        await call.agent(base.Transcript("caller", "Mera budget"))
        await call.agent(base.Transcript("caller", " pachas lakh"))
        assert "did not say that" in (await act(call, "c2", "search_properties"))["error"]
        assert (await act(call, "c3", "book_visit"))["booked"] is False
        await call.caller(voice(500) + silence(400))
        assert "results" in await act(call, "c4", "search_properties")
    assert call.log()["errors"] == ["caller words without any sound"]


async def test_a_quiet_caller_can_always_opt_out(tmp_path):
    class Tools(ToolRegistry):
        def execute(self, name, arguments, call_id=None):
            return {"recorded": True}

    async with Call(tmp_path, tools=Tools()) as call:
        await call.agent(base.Transcript("caller", "Do not call me again"))
        await call.agent(base.ToolCall("c1", "stop_contact", {}))
        assert dict(call.provider.results)["c1"] == {"recorded": True}


@pytest.mark.parametrize("database_works", [True, False])
async def test_the_recording_is_written_before_the_call_is_saved(tmp_path, database_works):
    target = tmp_path / "recordings" / "org" / "call.wav"
    seen = []

    async def save(*args):
        seen.append((args[-1], target.exists()))
        if not database_works:
            raise OSError("gone")

    args = {"save": save, "recording_path": "recordings/org/call.wav"}
    async with Call(tmp_path, session_args=args) as call:
        await call.caller(voice(100))
    assert seen == [("recordings/org/call.wav", True)] and target.exists()
    if database_works:
        assert not (tmp_path / "calls").exists()
    else:
        assert call.log()["recording"] == "recordings/org/call.wav"


async def test_tool_timeout_returns_error_without_blocking_audio(tmp_path):
    async with Call(tmp_path, tools=SlowTools(), session_args={"tool_timeout_s": 0.2}) as call:
        await call.agent(base.ToolCall("c1", "search_properties", {}))
        await call.caller(silence(40))
        assert len(call.provider.audio) == 2 and not call.provider.results
        await asyncio.sleep(0.25)
        assert "error" in call.provider.results[0][1]
        call.ws.disconnect()
        await assert_clean(call, "caller_hangup")


@pytest.mark.parametrize("how", ["hangup", "pending_tool"])
async def test_hangup_leaves_nothing_running(tmp_path, how):
    async with Call(tmp_path, tools=SlowTools()) as call:
        if how == "pending_tool":
            await call.agent(base.ToolCall("c1", "search_properties", {}))
        call.ws.disconnect()
        await assert_clean(call, "caller_hangup")


@pytest.mark.parametrize(
    "event,reason",
    [
        (base.Closed("gone"), "provider_closed"),
        (base.ProviderError("boom", "wss://x?key=SECRET", True), "provider_error"),
        (RuntimeError("wss://x?key=SECRET"), "provider_error"),
    ],
)
async def test_provider_drop_ends_cleanly(tmp_path, caplog, event, reason):
    async with Call(tmp_path) as call:
        call.provider.emit(event)
        await assert_clean(call, reason)
    assert call.ws.events("stop")
    assert "SECRET" not in caplog.text + json.dumps(call.log())


async def test_connect_failure_ends_cleanly(tmp_path, caplog):
    provider = FakeProvider(connect_error=OSError("wss://x?key=SECRET"))
    async with Call(tmp_path, provider) as call:
        await assert_clean(call, "connect_failed")
    assert call.ws.events("stop") and "SECRET" not in caplog.text + json.dumps(call.log())


async def test_the_log_says_why_a_connection_was_refused(tmp_path, caplog):
    provider = FakeProvider(connect_error=ProviderConnectError("quota used up"))
    async with Call(tmp_path, provider) as call:
        await assert_clean(call, "connect_failed")
    assert "quota used up" in caplog.text


async def test_max_duration(tmp_path):
    async with Call(tmp_path, max_call_seconds=60) as call:
        call.clock.advance(61)
        await assert_clean(call, "max_duration")
    assert call.ws.events("stop")


async def test_cancel_ends_cleanly(tmp_path):
    async with Call(tmp_path) as call:
        call.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call.task
        assert call.log()["end_reason"] == "cancelled"
        assert call.provider.closed and call.ws.closed
        assert asyncio.all_tasks() == {asyncio.current_task()}


@pytest.mark.parametrize("speech_ms,limit_s", [(1000, 1.0), (20_000, 6.0)])
async def test_end_call_lets_speech_finish_up_to_six_seconds(tmp_path, speech_ms, limit_s):
    async with Call(tmp_path) as call:
        await call.agent(base.AudioOut(voice(speech_ms)))
        await call.agent(base.ToolCall("c1", "end_call", {"reason": "bye"}))
        began = call.clock()
        while not call.task.done():
            if call.clock() - began < limit_s:
                assert not call.ws.events("stop")
            call.clock.advance(0.1)
            await asyncio.sleep(0.012)
            assert call.clock() - began < 7
        await assert_clean(call, "agent_ended")
    assert call.clock() - began >= limit_s
    assert call.ws.sent[-1]["event"] == "stop"


async def test_the_caller_is_told_about_the_recording(tmp_path):
    async with Call(tmp_path) as call:
        await call.caller(voice(100))
    assert call.provider.config.greeting_instruction.endswith(
        "Also mention, in a few natural words, that this call is recorded."
    )
    assert (tmp_path / "recordings" / call.log()["recording"]).exists()


async def test_nothing_is_recorded_or_announced_when_switched_off(tmp_path):
    async with Call(tmp_path, record_calls=False) as call:
        await call.caller(voice(100))
    assert not (tmp_path / "recordings").exists() and call.log()["recording"] is None
    assert "recorded" not in call.provider.config.greeting_instruction


async def test_recording_has_caller_left_and_trimmed_agent_right(tmp_path):
    async with Call(tmp_path) as call:
        await call.agent(base.AudioOut(voice(5000)))
        await call.caller(voice(500) + silence(500))
    with wave.open(str(tmp_path / "recordings" / call.log()["recording"])) as recording:
        assert (recording.getnchannels(), recording.getframerate()) == (2, 8000)
        audio = np.frombuffer(recording.readframes(recording.getnframes()), dtype="<i2")
    left, right = audio[0::2], audio[1::2]
    assert np.abs(left[:4000]).max() > 1000
    heard = np.flatnonzero(right)[-1] / 8000
    assert 0.25 <= heard <= 0.36  # cut at the flush, not the 5 s the model produced
    assert len(left) >= 8000


@pytest.mark.parametrize("said,asks", [("Yeh flat Noida mein", 1), ("Kaisa laga aapko?", 0)])
async def test_noise_does_not_stop_the_agent(tmp_path, said, asks):
    """The vendor stops generating, but what it already sent is still played."""
    async with Call(tmp_path, FakeProvider(emits_interrupted=True)) as call:
        await call.agent(base.Transcript("agent", f"AI assistant, call record hoti hai. {said}"))
        await call.agent(base.AudioOut(voice(1000)))
        await call.agent(base.Interrupted())
        for _ in range(20):
            call.clock.advance(0.1)
            await settle()
        assert call.provider.instructions == [] and not call.ws.events("clear")
        for _ in range(30):
            call.clock.advance(0.1)
            await settle()
        assert len(call.provider.instructions) == asks


async def test_an_introduction_the_caller_talked_over_is_given_again(tmp_path):
    saved = []

    async def save(end_reason, metrics, *rest):
        saved.append(metrics)

    async def quiet(call):
        for _ in range(3):
            call.clock.advance(1)
            await settle()

    provider = FakeProvider(emits_interrupted=True)
    args = {"save": save}
    async with Call(tmp_path, provider, session_args=args, record_calls=True) as call:
        await call.agent(base.AudioOut(voice(3000)))
        await call.agent(base.Transcript("agent", "I am Nira, the AI assistant, this is recorded"))
        await call.caller(voice(600))
        await call.agent(base.Interrupted())
        await call.agent(base.Transcript("caller", "Hello?"))
        await call.caller(silence(400))
        await call.agent(base.Transcript("agent", "Haan ji, boliye"))
        await quiet(call)
        [asked] = call.provider.instructions
        assert "AI assistant and that this call is recorded" in asked
        await call.agent(base.Transcript("agent", "Main Nira, एआई असिस्टेंट; call record ho rahi hai"))
        await quiet(call)
        assert len(call.provider.instructions) == 1
    assert saved[0]["introduced"] is True


async def test_a_complete_introduction_is_not_repeated(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.agent(base.Transcript("agent", "Namaste, main Nira, AI assistant"))
        call.clock.advance(5)
        await settle()
        assert call.provider.instructions == []


async def test_agent_waits_when_the_caller_really_spoke(tmp_path):
    async with Call(tmp_path, FakeProvider(emits_interrupted=True)) as call:
        await call.agent(base.AudioOut(voice(1000)))
        await call.agent(base.Interrupted())
        await call.agent(base.Transcript("caller", "ek minute"))
        call.clock.advance(5)
        await settle()
        assert call.provider.instructions == []


class PriceTools(ToolRegistry):
    def execute(self, name, args, tool_call_id=None):
        return {"results": [{"name": "Green Acres", "price_spoken": "eighty-five lakh"}]}


async def misquote(call, *deltas):
    await call.agent(base.ToolCall("c1", "search_properties", {}))
    for delta in deltas:
        await call.agent(base.Transcript("agent", delta))


async def pass_time(call, seconds=3):
    for _ in range(seconds * 2):
        call.clock.advance(0.5)
        await settle()


WRONG = ("iski keemat as", "si lakh pach", "aas thousand hai")
INTRO = "Main AI assistant, call record hoti hai. "


async def test_a_misquoted_price_is_corrected_once_when_all_is_quiet(tmp_path, caplog):
    saved = []

    async def save(end_reason, metrics, *rest):
        saved.append(metrics)

    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, PriceTools(), session_args={"save": save}) as call:
        await call.agent(base.AudioOut(voice(2000)))
        await misquote(call, INTRO, *WRONG, ". ")
        assert call.provider.instructions == []  # the agent is still speaking
        await pass_time(call, 6)
        [asked] = call.provider.instructions
        assert asked.startswith("[System note, not the caller]")
        assert "price of Green Acres" in asked and "eighty-five lakh" in asked
    assert saved[0]["errors"] == ["price misquoted"]
    assert "price misquoted" in caplog.text and "lakh" not in caplog.text


async def test_a_sentence_without_punctuation_is_checked_after_a_pause(tmp_path):
    async with Call(tmp_path, FakeProvider(emits_interrupted=True), PriceTools()) as call:
        await misquote(call, INTRO, *WRONG)
        await pass_time(call)
        assert len(call.provider.instructions) == 1


async def test_no_correction_when_the_agent_has_already_put_it_right(tmp_path):
    async with Call(tmp_path, FakeProvider(emits_interrupted=True), PriceTools()) as call:
        await misquote(call, INTRO, *WRONG, ". ", "Maaf kijiye, eighty-five lakh. ")
        await pass_time(call)
        assert call.provider.instructions == []


async def test_at_most_three_corrections_a_call(tmp_path):
    async with Call(tmp_path, FakeProvider(emits_interrupted=True), PriceTools()) as call:
        await misquote(call, INTRO)
        for _ in range(5):
            await call.agent(base.Transcript("agent", "Keemat assi lakh hai. "))
            await pass_time(call)
        assert len(call.provider.instructions) == 3


async def test_no_correction_for_a_provider_that_takes_no_instructions(tmp_path):
    async with Call(tmp_path, tools=PriceTools()) as call:
        await misquote(call, *WRONG, ". ")
        await pass_time(call)
        assert call.provider.instructions == []
    assert call.log()["errors"] == ["price misquoted"]


async def test_a_broken_price_check_does_not_affect_the_call(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("boom")

    for name in ("learn", "heard", "check"):
        monkeypatch.setattr(f"app.voice.price_check.PriceCheck.{name}", broken)
    async with Call(tmp_path, FakeProvider(emits_interrupted=True), PriceTools()) as call:
        await misquote(call, *WRONG, ". ")
        await call.agent(base.Transcript("caller", "haan"))
        assert call.provider.results
        assert not call.task.done()
        call.ws.disconnect()
        await assert_clean(call, "caller_hangup")


async def test_a_finished_intro_is_not_repeated_after_a_later_barge_in(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=True) as call:
        await call.agent(base.AudioOut(voice(3000)))
        await call.agent(
            base.Transcript("agent", "Main Nira hoon, AI assistant, call record ho rahi hai.")
        )
        # Let the greeting finish playing before the caller starts talking.
        for _ in range(35):
            call.clock.advance(0.1)
            await settle()
        await call.caller(voice(400))
        await call.agent(base.Interrupted())
        await call.agent(base.Transcript("caller", "Hello"))
        await call.caller(silence(400))
        await call.agent(base.Transcript("agent", "Boliye, kaise help karoon?"))
        await pass_time(call, 2)
        assert call.provider.instructions == []


async def test_an_intro_whose_audio_had_not_arrived_is_given_again(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=True) as call:
        await call.agent(
            base.Transcript("agent", "Main Nira hoon, AI assistant, call record ho rahi hai.")
        )
        await call.agent(base.AudioOut(voice(300)))
        await call.caller(voice(400))
        await call.agent(base.Interrupted())
        assert not call.session._disclosed
        await call.agent(base.Transcript("caller", "Hello"))
        await call.caller(silence(400))
        await call.agent(base.Transcript("agent", "Boliye, kaise help karoon?"))
        await pass_time(call, 2)
        assert "full introduction" in call.provider.instructions[0]


async def test_a_visit_booked_before_the_call_can_be_confirmed(tmp_path):
    from datetime import datetime

    from app.agent.persona import CallContext

    visit = {"property": "Green Acres", "time": "Tuesday 29 December, 11 AM", "reference": "V-7"}
    context = CallContext("Nira", "Demo Realty", datetime(2026, 12, 28, 15, 0), visits=[visit])
    provider = FakeProvider(emits_interrupted=True)
    async with Call(
        tmp_path, provider, record_calls=False, session_args={"context": context}
    ) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. "))
        await call.agent(base.Transcript("agent", "Your visit is booked for Tuesday. "))
        await pass_time(call, 2)
        assert call.provider.instructions == []
    assert call.log()["errors"] == []


async def test_an_interruption_without_words_gets_a_neutral_check_in(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. Yeh flat Noida mein"))
        await call.agent(base.AudioOut(voice(2000)))
        await call.caller(voice(400) + silence(300))
        await call.agent(base.Interrupted())
        # A cough: no transcript follows. Never silence, and never "I was saying".
        await pass_time(call, 2)
        assert call.provider.instructions == []
        await pass_time(call, 2)
        assert len(call.provider.instructions) == 1
        assert "invite them to go on" in call.provider.instructions[0]
        assert "'" not in call.provider.instructions[0].replace("caller's", "")  # no words to copy


async def test_an_interruption_with_words_gets_no_check_in(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. Yeh flat Noida mein"))
        await call.agent(base.AudioOut(voice(2000)))
        await call.caller(voice(400) + silence(300))
        await call.agent(base.Interrupted())
        await call.agent(base.Transcript("caller", "Ek minute"))
        await pass_time(call, 3)
        assert call.provider.instructions == []
        await pass_time(call, 5)  # but if no answer ever comes, it is asked for once
        [chased] = call.provider.instructions
        assert "waiting for you" in chased


@pytest.mark.parametrize("answered", [True, False])
async def test_a_turn_the_vendor_never_answers_is_chased_once(tmp_path, answered):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.caller(voice(600) + silence(300))
        await call.agent(base.Transcript("caller", "Thank you, bye."))
        if answered:
            await call.agent(base.AudioOut(voice(200)))
        await pass_time(call, 3)
        assert call.provider.instructions == []
        await pass_time(call, 6)
        assert len(call.provider.instructions) == (0 if answered else 1)


async def test_a_running_tool_is_not_chased(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.caller(voice(600) + silence(300))
        call.session._tool_tasks.add(task := asyncio.create_task(asyncio.sleep(60)))
        await pass_time(call, 7)
        assert call.provider.instructions == []
        call.session._tool_tasks.discard(task)
        task.cancel()


async def test_unverified_price_and_guardrail_violations_are_caught_and_steered(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. "))
        await call.agent(base.Transcript("agent", "Iski keemat assi lakh hai. "))
        await pass_time(call, 2)
        assert len(call.provider.instructions) == 1
        assert "without checking listings" in call.provider.instructions[0]
        await call.agent(base.Transcript("agent", "Aapka visit book ho gaya hai. "))
        await pass_time(call, 2)
        assert len(call.provider.instructions) == 2
        assert "book_visit has not confirmed" in call.provider.instructions[1]
    errors = call.log()["errors"]
    assert "price quoted without lookup" in errors
    assert "unconfirmed booking claimed" in errors


async def test_inbound_known_budget_does_not_trigger_unverified_price(tmp_path):
    from datetime import datetime

    from app.agent.persona import CallContext

    context = CallContext(
        "Nira",
        "Demo Realty",
        datetime(2026, 12, 28, 15, 0),
        {"budget_max_inr": 7_500_000},
    )
    provider = FakeProvider(emits_interrupted=True)
    async with Call(
        tmp_path, provider, record_calls=False, session_args={"context": context}
    ) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. "))
        await call.agent(base.Transcript("agent", "Iski keemat seventy-five lakh hai. "))
        await pass_time(call, 2)
        assert call.provider.instructions == []
    assert call.log()["errors"] == []


async def test_concurrent_tool_resolving_booking_claim_causes_no_false_alarm(tmp_path):
    release = asyncio.Event()

    class ConfirmingTools(ToolRegistry):
        async def execute(self, name, args, tool_call_id=None):
            await release.wait()
            return {"booked": True, "reference": "V-1234"}

    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, ConfirmingTools(), record_calls=False) as call:
        await call.agent(base.Transcript("agent", "Main AI assistant hoon. "))
        await call.agent(base.ToolCall("c1", "book_visit", {}))
        await call.agent(base.Transcript("agent", "Aapka visit book ho gaya hai. "))
        release.set()
        await pass_time(call, 2)
        assert call.provider.instructions == []
    assert call.log()["errors"] == []


CLIP = voice(400)


def sounds():
    return SoundPicker({(kind, "hi"): (CLIP,) for kind in ("wait", "listen")})


async def test_a_finished_turn_is_ended_at_once_and_each_stage_is_timed(tmp_path):
    provider = FakeProvider(emits_interrupted=True, accepts_turn_end=True)
    args = {"turn_score": lambda pcm: 0.95}
    async with Call(tmp_path, provider, record_calls=False, session_args=args) as call:
        await call.caller(voice(1000) + silence(100))
        await settle()  # the detector answers from its thread
        await call.caller(silence(240))
        assert provider.turns_ended == 0
        await call.caller(silence(240))
        assert provider.turns_ended == 1
        call.clock.advance(0.3)
        await call.agent(base.AudioOut(voice(200)))
    metrics = call.log()["metrics"]
    assert 440 <= metrics["turn_decide_ms"]["p50"] <= 460
    assert 400 <= metrics["model_ms"]["p50"] <= 500


async def test_an_unfinished_sentence_is_left_to_the_vendors_longer_limit(tmp_path):
    provider = FakeProvider(emits_interrupted=True, accepts_turn_end=True)
    args = {"turn_score": lambda pcm: 0.02}
    async with Call(tmp_path, provider, record_calls=False, session_args=args) as call:
        await call.caller(voice(1000) + silence(100))
        await settle()
        await call.caller(silence(1500))
        assert provider.turns_ended == 0


class HeldTools(ToolRegistry):
    def __init__(self):
        super().__init__()
        self.release = asyncio.Event()

    async def execute(self, name, args, tool_call_id=None):
        await self.release.wait()
        return {"results": []}


async def test_a_slow_lookup_is_covered_once_and_is_not_counted_as_a_reply(tmp_path):
    tools = HeldTools()
    async with Call(
        tmp_path, tools=tools, record_calls=False, session_args={"sounds": sounds()}
    ) as call:
        await call.caller(voice(600) + silence(300))
        await call.agent(base.ToolCall("1", "search_properties", {"city": "Noida"}))
        call.clock.advance(0.5)
        await settle()
        assert not call.ws.events("media")
        call.clock.advance(0.3)
        await settle()
        assert call.ws.events("media")
        for _ in range(8):  # it plays to its end, once
            call.clock.advance(0.5)
            await settle()
        assert len(call.ws.events("media")) == len(CLIP) // 1600
        tools.release.set()
        await call.agent(base.AudioOut(voice(200)))
    metrics = call.log()["metrics"]
    assert metrics["counts"] == {"wait_sound": 1}
    assert metrics["reply_delay_ms"]["count"] == 1
    assert metrics["reply_delay_ms"]["p50"] > 4000  # the real answer, not the clip


@pytest.mark.parametrize("how", ["fast answer", "switched off", "ending"])
async def test_no_wait_sound_without_a_wait(tmp_path, how):
    tools = HeldTools()
    async with Call(
        tmp_path,
        tools=tools,
        record_calls=False,
        wait_sounds=how != "switched off",
        session_args={"sounds": sounds()},
    ) as call:
        name = "end_call" if how == "ending" else "search_properties"
        await call.agent(base.ToolCall("1", name, {}))
        if how == "fast answer":
            tools.release.set()
            await call.agent(base.AudioOut(silence(20)))
        for _ in range(4):
            call.clock.advance(0.4)
            await settle()
        assert "wait_sound" not in call.session.metrics.summary()["counts"]


@pytest.mark.parametrize(
    ("enabled", "said", "played"),
    [(True, "hum log soch rahe the", 1), (True, "mera number", 0), (False, "hum log", 0)],
)
async def test_a_listening_sound_only_in_a_long_story_and_never_over_a_number(
    tmp_path, enabled, said, played
):
    provider = FakeProvider(emits_interrupted=True, accepts_turn_end=True)
    args = {"turn_score": lambda pcm: 0.02, "sounds": sounds()}
    async with Call(
        tmp_path, provider, record_calls=False, listen_sounds=enabled, session_args=args
    ) as call:
        await call.agent(base.Transcript("caller", said))
        await call.caller(voice(1500) + silence(100))
        await settle()
        await call.caller(silence(300))
        assert not call.ws.events("media")  # not long enough yet
        await call.caller(voice(3000) + silence(100))
        await settle()
        await call.caller(silence(400))
        counts = call.session.metrics.summary()["counts"]
        assert counts.get("listen_sound", 0) == played


async def test_a_male_form_gets_a_silent_note_after_the_reply_and_is_counted(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.agent(base.Transcript("caller", "Noida mein flat chahiye"))
        await call.agent(base.AudioOut(voice(400)))
        await call.agent(
            base.Transcript("agent", "Main AI assistant hoon. Main check karta hoon. ")
        )
        assert provider.notes == []  # still talking: a note now could cut the reply short
        await pass_time(call, 2)
        assert len(provider.notes) == 1 and "feminine" in provider.notes[0]
        assert provider.instructions == []  # nothing is said aloud about it
    assert call.log()["metrics"]["counts"] == {"male_grammar": 1}


async def test_sounds_without_words_are_never_chased_and_words_only_a_few_times(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        for _ in range(2):
            await call.caller(voice(400) + silence(300))
            await pass_time(call, 7)
        assert provider.instructions == []
        for _ in range(5):
            await call.caller(voice(400) + silence(300))
            await call.agent(base.Transcript("caller", "Hello?"))
            await pass_time(call, 7)
        assert len(provider.instructions) == 3


async def test_an_answer_already_being_written_is_not_chased(tmp_path):
    provider = FakeProvider(emits_interrupted=True)
    async with Call(tmp_path, provider, record_calls=False) as call:
        await call.caller(voice(400) + silence(300))
        await call.agent(base.Transcript("caller", "Hello?"))
        await call.agent(base.Transcript("agent", "Main AI assistant hoon"))
        await pass_time(call, 7)
        assert not any("waiting for you" in i for i in provider.instructions)


@pytest.mark.parametrize(
    ("changes", "plays"),
    [
        ({"voice_provider": "gemini_live"}, True),
        ({"voice_provider": "gemini_live", "gemini_live_voice": "Kore"}, False),
        ({"voice_provider": "gpt_live"}, False),
    ],
)
async def test_clips_play_only_in_the_agents_own_voice(tmp_path, changes, plays):
    tools = HeldTools()
    async with Call(tmp_path, tools=tools, record_calls=False, **changes) as call:
        await call.agent(base.ToolCall("1", "search_properties", {}))
        call.clock.advance(0.8)
        await settle()
        assert bool(call.ws.events("media")) is plays


async def test_a_wait_clip_does_not_count_as_the_introduction(tmp_path):
    tools = HeldTools()
    args = {"sounds": sounds()}
    async with Call(tmp_path, tools=tools, record_calls=False, session_args=args) as call:
        await call.agent(base.ToolCall("1", "search_properties", {}))
        for _ in range(4):
            call.clock.advance(0.5)
            await settle()
        assert call.session.pacer.played_ms == 400
        assert call.session._agent_played_ms == 0
