"""One phone call: joins the Exotel websocket, the voice model and the tools."""

import asyncio
import inspect
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from app.agent.persona import build_session_config
from app.settings import Settings
from app.voice import exotel
from app.voice.call_log import CallLog, Recorder, may_record
from app.voice.metrics import CallMetrics
from app.voice.playback import PlaybackPacer
from app.voice.providers import base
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
RECORDING_NOTICE = "Also say this test call is being recorded."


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
    ) -> None:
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

    async def run(self) -> str:
        """Run the call to its end and return why it ended."""
        self._started_at = self.metrics.started_at = self._clock()
        self._log = CallLog(
            self._start, self._provider.name, self._provider.model, self._settings.data_dir
        )
        tasks: dict[str, asyncio.Task] = {}
        try:
            extra = ""
            if may_record(self._start.from_number, self._settings.record_test_numbers):
                self._recorder = Recorder(self._started_at)
                extra = RECORDING_NOTICE
            config = build_session_config(self._settings, self._tools.specs(), extra)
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
        # Only the type: exception text can carry a URL with an API key.
        logger.error("call %s: %s (%s)", self._log.call_id, reason, type(exc).__name__)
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
            if isinstance(event, SpeechStart):
                self.metrics.caller_speech_start(event.at)
                self._overlap_start = event.at if self.pacer.is_speaking else None
            else:
                self.metrics.caller_speech_end(event.at)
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

    async def _interrupt(self) -> None:
        await self.pacer.flush()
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
            self._log.transcript(event.speaker, event.text)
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
            self.pacer.push(event.pcm)
            await self.pacer.pump()
        elif isinstance(event, base.Interrupted):
            await self._interrupt()
        elif isinstance(event, base.ToolCall):
            task = asyncio.create_task(self._run_tool(event), name=f"tool-{event.name}")
            self._tool_tasks.add(task)
            task.add_done_callback(self._tool_tasks.discard)

    async def _execute(self, call: base.ToolCall) -> dict:
        execute = self._tools.execute
        if inspect.iscoroutinefunction(execute):
            return await execute(call.name, call.arguments)
        return await asyncio.to_thread(execute, call.name, call.arguments)

    async def _run_tool(self, call: base.ToolCall) -> None:
        began = self._clock()
        try:
            result = await asyncio.wait_for(self._execute(call), self._tool_timeout_s)
        except TimeoutError:
            result = {"error": "The tool took too long. Say the team will confirm."}
        except Exception as exc:
            logger.error("tool %s failed (%s)", call.name, type(exc).__name__)
            result = {"error": "The tool failed."}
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
            await asyncio.sleep(TICK_S)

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
        try:
            self.log_path = await self._log.write(
                self.end_reason or "error", self.metrics.summary(), self._recorder
            )
        except Exception as exc:
            logger.error("call %s: could not write log (%s)", self._log.call_id, type(exc).__name__)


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
