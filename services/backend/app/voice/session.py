"""One phone call: joins the Exotel websocket, the voice model and the tools."""

import asyncio
import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.agent.persona import CallContext, build_session_config
from app.settings import Settings
from app.tools.call_tools import NOT_CONFIRMED
from app.voice import exotel
from app.voice.call_log import CallLog, Recorder
from app.voice.guardrails import CallGuard, GuardViolation
from app.voice.metrics import CallMetrics
from app.voice.playback import PlaybackPacer
from app.voice.price_check import Misquote, PriceCheck, split_sentences
from app.voice.providers import base
from app.voice.providers.errors import ProviderConnectError
from app.voice.vad import CallerVad, SpeechStart

logger = logging.getLogger(__name__)

TICK_S = 0.01
TOOL_TIMEOUT_S = 8.0
CONNECT_TIMEOUT_S = 10.0
END_DRAIN_S = 6.0
END_QUIET_S = 0.7
CLOSE_TIMEOUT_S = 16.0  # a vendor may take up to 15 s to confirm a close
DRAIN_EVENTS_S = 2.0
SEND_TIMEOUT_S = 2.0
# After we cut the agent off, audio still arriving while the caller talks is the old reply.
MAX_SUPPRESS_S = 3.0
# Cut off by a cough or noise: if nobody is talking after this long, the agent carries on.
RESUME_AFTER_S = 1.8
# A vendor that stops the agent when our detector heard nothing for this long reacted to noise.
NOISE_AFTER_S = 1.0
SENTENCE_ENDS = tuple(".?!।…")
RESUME_INSTRUCTION = (
    "[System note, not the caller] A noise cut you off and the caller said nothing. In a few words"
    " pick up naturally, such as 'haan ji, main keh rahi thi', and finish your last point briefly."
)
# Cut off by a sound our detector took for speech, with no caller words after it: a cough, or words
# that were not understood. Wait longer, then only invite them to speak.
CHECK_IN_AFTER_S = 3.0
CHECK_IN_INSTRUCTION = (
    "[System note, not the caller] You stopped because you heard the caller, but no words came"
    " through. In two or three words in the caller's language, invite them to go on, such as"
    " 'ji, boliye?'. Then stop and listen."
)
RECORDING_NOTICE = "Also mention, in a few natural words, that this call is recorded."
# Every caller must hear that this is an AI and, if so, that the call is recorded, even if they
# talked over the greeting.
SAYS_AI = re.compile(
    r"\bA\.?\s*I\.?\b|artificial\s+intelligence|ए\.?\s*आई|एआई|आर्टिफिशियल",
    re.IGNORECASE,
)
SAYS_RECORDED = re.compile(
    r"record|रिकॉर्ड|रिकार्ड|रेकॉर्ड|रेकार्ड|रिकोर्ड",
    re.IGNORECASE,
)
DISCLOSE_AFTER_S = 0.8
DISCLOSE_TRIES = 3
# An interruption with less unheard audio than this means the intro had already finished playing.
INTRO_PLAYED_GRACE_MS = 250
# Transcripts can arrive before their audio. Nobody speaks faster than this, so less audio than this
# per character means the introduction was not played yet.
INTRO_MIN_MS_PER_CHAR = 40
DISCLOSE_INSTRUCTION = (
    "[System note, not the caller] The caller has not yet heard your full introduction. In one"
    " short natural sentence in the caller's language, mention that you are the AI"
    " assistant{recorded}. Then stop and listen."
)

PRICE_ERROR = "price misquoted"
UNVERIFIED_PRICE_ERROR = "price quoted without lookup"
MAX_CORRECTIONS = 3
CORRECT_AFTER_S = 0.5
# Transcripts often end without punctuation: after this much quiet the sentence is over.
SENTENCE_DONE_S = 0.8
MAX_SENTENCE = 1000
CORRECT_ONE = (
    "[System note, not the caller] You misstated the price of {name}. The correct price is {price},"
    " said exactly in these words. Correct yourself in one short friendly sentence in the caller's"
    " language."
)
CORRECT_LIST = (
    "[System note, not the caller] You misstated a price. These are the correct prices, to be said"
    " exactly in these words: {prices}. Correct yourself in one short friendly sentence in the"
    " caller's language."
)
CORRECT_UNVERIFIED_PRICE = (
    "[System note, not the caller] You stated a property price without checking listings first."
    " Never guess prices. Call search_properties or clarify in one short sentence in the caller's"
    " language that you will check the verified price."
)

SaveCall = Callable[
    [str, dict, dict | None, list[tuple[str, str, int | None]], str | None], Awaitable[None]
]
"""Stores (end_reason, metrics, usage, turns, recording_path). Raises if it could not."""


# A model can "hear" words on a silent line. Transcripts trail the speech, so allow for that.
UNHEARD_GRACE_S = 5.0
UNHEARD_ERROR = "caller words without any sound"
UNHEARD_RESULT = {
    "error": "The line was silent: the caller did not say that. Do not use it. Ask them again."
}
# What must never wait for a detector that may have missed a quiet caller.
ALWAYS_ALLOWED = {"end_call", "request_human", "stop_contact"}


class CallSession:
    """The websocket needs Starlette's receive(), send_text() and close()."""

    def __init__(
        self,
        websocket: Any,
        start: exotel.Start,
        provider: base.VoiceProvider,
        tools: Any,
        settings: Settings,
        clock: Callable[[], float] = time.monotonic,
        vad: CallerVad | None = None,
        tool_timeout_s: float = TOOL_TIMEOUT_S,
        context: CallContext | None = None,
        save: SaveCall | None = None,
        call_id: str | None = None,
        recording_path: str | None = None,
    ) -> None:
        self._context = context
        self._save = save
        self._call_id = call_id
        self._recording_path = recording_path
        self._ws = websocket
        self._start = start
        self._provider = provider
        self._tools = tools
        self._settings = settings
        self._clock = clock
        self._tool_timeout_s = tool_timeout_s
        self._vad = vad or CallerVad()
        self.metrics = CallMetrics()
        self.pacer = PlaybackPacer(
            self._send, start.stream_sid, settings.playback_lead_ms, clock, self._on_audio
        )
        self.end_reason: str | None = None
        self.log_path = None
        self._done = asyncio.Event()
        self._connected = False
        self._ending = False
        self._tool_tasks: set[asyncio.Task] = set()
        self._recorder: Recorder | None = None
        self._log: CallLog
        self._started_at = 0.0
        self._overlap_start: float | None = None
        self._barged = False
        self._suppress_until = 0.0
        self._hangup_requested_at: float | None = None
        self._quiet_since: float | None = None
        self._cut_off_at: float | None = None
        self._cut_off_by_sound = False  # the caller's side made a sound, not just the vendor
        self._heard_at: float | None = None
        self._unheard = False
        self._agent_said = ""
        self._intro = ""  # what the agent has said, until it has introduced itself
        self._intro_from_ms = 0  # audio played before that
        self._disclosed = False
        self._disclose_tries = 0
        self._silent_since: float | None = None
        self._prices = PriceCheck()
        if context and not context.outbound:
            for key in ("budget_min_inr", "budget_max_inr"):
                val = context.known.get(key)
                if type(val) is int and val > 0:
                    self._prices.allow_amount(val)
        self._call_guard = CallGuard(
            context.visits if context else (), context.now.date() if context else None
        )
        self._sentence = ""  # agent words not yet checked
        self._sentence_at = 0.0
        self._to_correct: list[Misquote] = []
        self._guard_notes: list[GuardViolation] = []
        self._corrections = 0
        self._calm_since: float | None = None

    async def run(self) -> str:
        """Run the call to its end and return why it ended."""
        self._started_at = self.metrics.started_at = self._clock()
        self._log = CallLog(
            self._start,
            self._provider.name,
            self._provider.model,
            self._settings.data_dir,
            self._call_id,
        )
        tasks: dict[str, asyncio.Task] = {}
        try:
            extra = ""
            if self._settings.record_calls:
                self._recorder = Recorder(self._started_at)
                extra = RECORDING_NOTICE
            config = build_session_config(
                self._settings, self._tools.specs(), extra, context=self._context
            )
            for name, work in (
                ("reader", self._read_caller()),
                ("events", self._run_provider(config)),
                ("ticker", self._tick()),
            ):
                reason = "provider_error" if name == "events" else "error"
                tasks[name] = asyncio.create_task(self._guard(work, reason), name=name)
            await self._done.wait()
        except asyncio.CancelledError:
            self._end("cancelled")
            raise
        except Exception as exc:
            self._fail("error", exc)
        finally:
            cleanup = asyncio.create_task(self._cleanup(tasks))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        return self.end_reason or "error"

    def _end(self, reason: str) -> None:
        if self.end_reason is None:
            self.end_reason = reason
        self._done.set()

    def _fail(self, reason: str, exc: Exception) -> None:
        # Only the type: exception text can carry a URL with an API key. Our own connect error is
        # written to be safe, and it says why, such as a used-up quota.
        why = f": {exc}" if isinstance(exc, ProviderConnectError) else ""
        logger.error("call %s: %s (%s%s)", self._log.call_id, reason, type(exc).__name__, why)
        self._log.errors.append(f"{reason}: {type(exc).__name__}")
        self._end(reason)

    async def _guard(self, work: Any, reason: str) -> None:
        try:
            await work
        except Exception as exc:
            self._fail(reason, exc)

    async def _send(self, message: dict) -> None:
        try:
            await self._ws.send_text(json.dumps(message))
        except Exception:
            self._end("caller_hangup")

    async def _read_caller(self) -> None:
        while True:
            try:
                frame = await self._ws.receive()
            except Exception:
                return self._end("caller_hangup")
            if frame["type"] == "websocket.disconnect":
                return self._end("caller_hangup")
            message = exotel.parse_message(frame.get("text") or frame.get("bytes") or "")
            if isinstance(message, exotel.Media):
                await self._caller_audio(message.pcm)
            elif isinstance(message, exotel.Mark):
                self.pacer.ack(message.name)
            elif isinstance(message, exotel.Stop):
                return self._end("caller_hangup")

    async def _caller_audio(self, pcm: bytes) -> None:
        if self._connected:
            try:
                await self._provider.send_audio(pcm)
            except Exception as exc:
                return self._fail("provider_error", exc)
        now = self._clock()
        if self._recorder:
            self._recorder.caller(pcm, now)
        for event in self._vad.process(pcm, now):
            self._barged = False
            self._heard_at = now
            if isinstance(event, SpeechStart):
                self._unheard = False
                self.metrics.caller_speech_start(event.at)
                if caller_spoke := getattr(self._tools, "caller_spoke", None):
                    caller_spoke()
                self._overlap_start = event.at if self.pacer.is_speaking else None
            else:
                self.metrics.caller_speech_end(event.at)
                if self._cut_off_at is not None:
                    self._cut_off_at = now
                self._overlap_start = None
                self._suppress_until = 0.0
        if (
            not self._provider.capabilities.emits_interrupted
            and not self._barged
            and self._vad.speech_ms >= self._settings.barge_in_ms
            and self.pacer.is_speaking
        ):
            self._barged = True
            self._suppress_until = now + MAX_SUPPRESS_S
            await self._interrupt()

    def _has_disclosure(self) -> bool:
        recorded = self._recorder is not None
        return bool(SAYS_AI.search(self._intro)) and (
            not recorded or bool(SAYS_RECORDED.search(self._intro))
        )

    def _intro_played(self) -> bool:
        """Enough audio has played for the words that introduce the agent to have been heard."""
        needed = [SAYS_AI, SAYS_RECORDED] if self._recorder else [SAYS_AI]
        end = max(m.end() if (m := p.search(self._intro)) else 0 for p in needed)
        return self.pacer.played_ms - self._intro_from_ms >= end * INTRO_MIN_MS_PER_CHAR

    async def _interrupt(self) -> None:
        flushed_ms = await self.pacer.flush()
        if not self._disclosed:
            if (
                flushed_ms < INTRO_PLAYED_GRACE_MS
                and self._has_disclosure()
                and self._intro_played()
            ):
                self._disclosed = True
            else:
                self._intro = ""  # some of it was never heard
                self._intro_from_ms = self.pacer.played_ms
        self._sentence = ""
        now = self._clock()
        self.metrics.agent_flushed(now)
        if self._recorder:
            self._recorder.trim_agent(now)
        if self._overlap_start is not None:
            self.metrics.barge_in(self._overlap_start, now)
            self._overlap_start = None

    def _on_audio(self, pcm: bytes, sent_at: float, play_at: float) -> None:
        self.metrics.agent_audio(pcm, sent_at, play_at)
        if self._recorder:
            self._recorder.agent(pcm, play_at)

    async def _run_provider(self, config: base.SessionConfig) -> None:
        try:
            await asyncio.wait_for(self._provider.connect(config), CONNECT_TIMEOUT_S)
        except Exception as exc:
            return self._fail("connect_failed", exc)
        self._connected = True
        async for event in self._provider.events():
            await self._handle(event)
        self._end("provider_closed")

    async def _handle(self, event: base.VoiceEvent) -> None:
        if isinstance(event, base.Closed):
            self._log.usage = event.usage
            self._end("provider_closed")
        elif isinstance(event, base.Transcript):
            if event.speaker == "caller":
                self._cut_off_at = None
                self._check_heard(event.text)
                self._learn_heard(event.text)
            else:
                self._agent_said = (self._agent_said + event.text)[-40:]
                if not self._disclosed:
                    self._intro += event.text
                self._agent_wrote(event.text)
            at_ms = round((self._clock() - self._started_at) * 1000)
            self._log.transcript(event.speaker, event.text, at_ms)
        elif isinstance(event, base.ProviderError):
            logger.warning("call %s: provider error %s", self._log.call_id, event.code)
            self._log.errors.append(f"provider: {event.code}")
            if event.fatal:
                self._end("provider_error")
        elif self._ending:
            return
        elif isinstance(event, base.AudioOut):
            if self._vad.speaking and self._clock() < self._suppress_until:
                return
            self._cut_off_at = None
            self.pacer.push(event.pcm)
            await self.pacer.pump()
        elif isinstance(event, base.Interrupted):
            if self.pacer.is_speaking and self._only_noise():
                # Play what we have. If the sentence was left unfinished, ask for the rest.
                if not self._agent_said.rstrip().endswith(SENTENCE_ENDS):
                    self._cut_off_at = self._clock()
                    self._cut_off_by_sound = False
                return
            if self.pacer.is_speaking:
                self._cut_off_at = self._clock()
                self._cut_off_by_sound = True
                self._log.interruptions.append(round(self._cut_off_at - self._started_at, 2))
            await self._interrupt()
        elif isinstance(event, base.ToolCall):
            task = asyncio.create_task(self._run_tool(event), name=f"tool-{event.name}")
            self._tool_tasks.add(task)
            task.add_done_callback(self._tool_tasks.discard)

    def _only_noise(self) -> bool:
        if self._vad.speaking:
            return False
        return self._heard_at is None or self._clock() - self._heard_at > NOISE_AFTER_S

    def _check_heard(self, text: str) -> None:
        if self._unheard or not text.strip() or self._vad.speaking:
            return
        if self._heard_at is None or self._clock() - self._heard_at > UNHEARD_GRACE_S:
            self._unheard = True
            logger.warning("call %s: %s", self._log.call_id, UNHEARD_ERROR)
            self._log.errors.append(UNHEARD_ERROR)

    def _learn_heard(self, text: str) -> None:
        if self._unheard:
            return
        try:
            self._prices.heard(text)
            self._call_guard.heard_caller(text)
        except Exception as exc:
            self._price_check_failed(exc)

    def _agent_wrote(self, text: str) -> None:
        """Check each sentence of the agent's once it is complete."""
        try:
            self._sentence_at = self._clock()
            sentences, rest = split_sentences(self._sentence + text)
            self._sentence = rest[-MAX_SENTENCE:]
            for sentence in sentences:
                self._check_prices(sentence)
        except Exception as exc:
            self._price_check_failed(exc)

    def _finish_sentence(self) -> None:
        sentence, self._sentence = self._sentence, ""
        if not sentence:
            return
        try:
            self._check_prices(sentence)
        except Exception as exc:
            self._price_check_failed(exc)

    def _record_error(self, label: str) -> None:
        logger.warning("call %s: %s", self._log.call_id, label)
        if label not in self._log.errors:
            self._log.errors.append(label)

    def _reconcile_after_tools(self, final: bool = False) -> None:
        self._to_correct = [
            m for m in self._to_correct if not (m.unverified and self._prices.allows(m.rupees))
        ]
        self._guard_notes = [
            v for v in self._guard_notes if not self._call_guard.is_resolved(v.kind)
        ]
        current = asyncio.current_task()
        active_other_tools = any(t is not current and not t.done() for t in self._tool_tasks)
        if final or not active_other_tools:
            if any(m.unverified for m in self._to_correct):
                self._record_error(UNVERIFIED_PRICE_ERROR)
            for violation in self._guard_notes:
                self._record_error(violation.error_code)

    def _check_prices(self, sentence: str) -> None:
        # Said right since: nothing left to correct.
        self._to_correct = [
            m
            for m in self._to_correct
            if m.rupees is None or not self._prices.states(sentence, m.rupees)
        ]
        found = self._prices.check(sentence)
        if found:
            error_label = UNVERIFIED_PRICE_ERROR if found.unverified else PRICE_ERROR
            waiting = {(m.property_name, m.rupees, m.unverified) for m in self._to_correct}
            if (found.property_name, found.rupees, found.unverified) not in waiting:
                self._to_correct.append(found)
            if not self._tool_tasks or not found.unverified:
                self._record_error(error_label)
        violation = self._call_guard.check_sentence(sentence)
        if violation:
            if violation.kind not in {v.kind for v in self._guard_notes}:
                self._guard_notes.append(violation)
            if not self._tool_tasks:
                self._record_error(violation.error_code)

    def _price_check_failed(self, exc: Exception) -> None:
        logger.error("call %s: price check failed (%s)", self._log.call_id, type(exc).__name__)

    async def _correct_price(self, now: float) -> None:
        """Once both sides are quiet and no tool is running, have the agent put a price right."""
        if self.pacer.is_speaking or self._vad.speaking or self._tool_tasks:
            self._calm_since = None
            return
        if self._sentence and now - self._sentence_at >= SENTENCE_DONE_S:
            self._finish_sentence()
        if self._calm_since is None:
            self._calm_since = now
        if (
            (not self._to_correct and not self._guard_notes)
            or self._sentence
            or now - self._calm_since < CORRECT_AFTER_S
            or self._cut_off_at is not None
            or self._hangup_requested_at is not None
            or self._corrections >= MAX_CORRECTIONS
            or not self._provider.capabilities.supports_instructions
        ):
            return
        if self._to_correct:
            wrong = self._to_correct.pop(0)
            if wrong.unverified:
                instruction = CORRECT_UNVERIFIED_PRICE
            elif wrong.price:
                name = wrong.property_name or "the property"
                instruction = CORRECT_ONE.format(name=name, price=wrong.price)
            else:
                listed = [
                    f"{name or 'property'}: {price}" for name, price in self._prices.trusted()
                ]
                instruction = CORRECT_LIST.format(prices="; ".join(listed[-6:]))
        else:
            instruction = self._guard_notes.pop(0).instruction
        self._corrections += 1
        self._calm_since = None
        await self._provider.send_instruction(instruction)

    async def _execute(self, call: base.ToolCall) -> dict:
        if self._unheard and call.name not in ALWAYS_ALLOWED:
            refused = {"booked": False} if call.name == "book_visit" else {}
            return {**UNHEARD_RESULT, **refused}
        execute = self._tools.execute
        if inspect.iscoroutinefunction(execute):
            return await execute(call.name, call.arguments, call.call_id)
        return await asyncio.to_thread(execute, call.name, call.arguments, call.call_id)

    async def _run_tool(self, call: base.ToolCall) -> None:
        began = self._clock()
        try:
            result = await asyncio.wait_for(self._execute(call), self._tool_timeout_s)
        except TimeoutError:
            result = {"error": "The tool took too long. Say the team will confirm."}
            if call.name == "book_visit":
                result = dict(NOT_CONFIRMED)
        except Exception as exc:
            logger.error("tool %s failed (%s)", call.name, type(exc).__name__)
            result = {"error": "The tool failed."}
            if call.name == "book_visit":
                result = dict(NOT_CONFIRMED)
        duration_ms = (self._clock() - began) * 1000
        self.metrics.tool(duration_ms)
        self._log.tool_calls.append(
            {
                "name": call.name,
                "arguments": call.arguments,
                "result": result,
                "duration_ms": round(duration_ms),
            }
        )
        try:
            self._prices.learn(result)
            self._call_guard.record_tool(call.name, call.arguments, result)
            self._reconcile_after_tools()
        except Exception as exc:
            self._price_check_failed(exc)
        try:
            await self._provider.send_tool_result(call.call_id, result)
        except Exception as exc:
            return self._fail("provider_error", exc)
        if call.name == "end_call" and "error" not in result and not self._hangup_requested_at:
            self._hangup_requested_at = self._clock()

    async def _tick(self) -> None:
        while True:
            await self.pacer.pump()
            now = self._clock()
            if now - self._started_at >= self._settings.max_call_seconds:
                return self._end("max_duration")
            if self._hangup_requested_at is not None:
                if self.pacer.is_speaking:
                    self._quiet_since = None
                elif self._quiet_since is None:
                    self._quiet_since = now
                quiet = self._quiet_since is not None and now - self._quiet_since >= END_QUIET_S
                if quiet or now - self._hangup_requested_at >= END_DRAIN_S:
                    return self._end("agent_ended")
            if self._cut_off_at is not None and (self.pacer.is_speaking or self._tool_tasks):
                self._cut_off_at = now
            wait_s = CHECK_IN_AFTER_S if self._cut_off_by_sound else RESUME_AFTER_S
            if (
                self._cut_off_at is not None
                and not self._vad.speaking
                and now - self._cut_off_at >= wait_s
            ):
                self._cut_off_at = None
                if self._provider.capabilities.supports_instructions:
                    await self._provider.send_instruction(
                        CHECK_IN_INSTRUCTION if self._cut_off_by_sound else RESUME_INSTRUCTION
                    )
            await self._disclose(now)
            await self._correct_price(now)
            await asyncio.sleep(TICK_S)

    async def _disclose(self, now: float) -> None:
        """Once both sides are quiet, check the introduction was heard; if not, ask for it."""
        if self._disclosed or not self._intro:
            return
        if self.pacer.is_speaking or self._vad.speaking or self._tool_tasks:
            self._silent_since = None
            return
        if self._silent_since is None:
            self._silent_since = now
        recorded = self._recorder is not None
        if self._has_disclosure():
            # Its audio may still be on the way.
            if self._intro_played() or now - self._silent_since >= DISCLOSE_AFTER_S:
                self._disclosed = True
        elif (
            now - self._silent_since >= DISCLOSE_AFTER_S
            and self._disclose_tries < DISCLOSE_TRIES
            and self._hangup_requested_at is None
            and self._provider.capabilities.supports_instructions
        ):
            self._disclose_tries += 1
            self._intro = ""
            self._intro_from_ms = self.pacer.played_ms
            self._silent_since = None
            also = " and that this call is recorded" if recorded else ""
            await self._provider.send_instruction(DISCLOSE_INSTRUCTION.format(recorded=also))

    async def _cleanup(self, tasks: dict[str, asyncio.Task]) -> None:
        self._ending = True
        events = tasks.pop("events", None)
        await _cancel([*tasks.values(), *self._tool_tasks])
        if self.end_reason != "caller_hangup":
            stop = json.dumps(exotel.stop_message(self._start.stream_sid))
            await _quietly(self._ws.send_text(stop), SEND_TIMEOUT_S)
        await _quietly(self._ws.close(code=1000, reason=self.end_reason or "error"), SEND_TIMEOUT_S)
        if events and not self._connected:
            await _cancel([events])
        await _quietly(self._provider.close(), CLOSE_TIMEOUT_S)
        if events and not events.done():
            # Give the provider a moment to deliver its final Closed event with usage.
            await asyncio.wait([events], timeout=DRAIN_EVENTS_S)
            await _cancel([events])
        self._finish_sentence()
        self._reconcile_after_tools(final=True)
        await self._store_outcome(self.end_reason or "error")

    async def _store_outcome(self, end_reason: str) -> None:
        """The database if this call has one; otherwise, or if that fails, a redacted file."""
        summary = self.metrics.summary()
        saved = False
        recording = None
        if self._save:
            # The audio first, so the stored row only ever names a file that exists.
            recording = await self._write_recording()
            metrics = {
                **summary,
                "interruptions_at_s": self._log.interruptions,
                "errors": self._log.errors,
                "introduced": self._disclosed,
            }
            try:
                await self._save(end_reason, metrics, self._log.usage, self._log.turns(), recording)
                saved = True
            except Exception as exc:
                logger.error(
                    "call %s: could not save to the database (%s)",
                    self._log.call_id,
                    type(exc).__name__,
                )
        if saved:
            return
        try:
            unwritten = None if self._save else self._recorder
            self.log_path = await self._log.write(end_reason, summary, unwritten, recording)
        except Exception as exc:
            logger.error("call %s: could not write log (%s)", self._log.call_id, type(exc).__name__)

    async def _write_recording(self) -> str | None:
        if not self._recorder or not self._recording_path:
            return None
        try:
            await self._log.write_recording(self._recorder, self._recording_path)
        except Exception as exc:
            logger.error(
                "call %s: could not write the recording (%s)",
                self._log.call_id,
                type(exc).__name__,
            )
            return None
        return self._recording_path


async def _cancel(tasks: list[asyncio.Task]) -> None:
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def _quietly(work: Any, limit_s: float) -> None:
    """Best-effort shutdown step: the other side may already be gone."""
    try:
        await asyncio.wait_for(work, limit_s)
    except Exception as exc:
        logger.debug("shutdown step failed (%s)", type(exc).__name__)
