"""OpenAI GPT-Live adapter, plus the websocket session handling shared with other adapters.

Wire format: docs/voice-protocols.md.
"""

import asyncio
import base64
import itertools
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from app.voice.audio import mulaw_to_pcm16, pcm16_to_mulaw
from app.voice.providers.base import (
    AudioOut,
    Capabilities,
    Closed,
    ProviderError,
    SessionConfig,
    ToolCall,
    Transcript,
    VoiceEvent,
)
from app.voice.providers.errors import ProviderConnectError

log = logging.getLogger(__name__)

# websockets logs the request line, including any key in the URL, at DEBUG. Keep it silent.
_wire_log = logging.getLogger(__name__ + ".wire")
_wire_log.setLevel(logging.CRITICAL + 1)
_wire_log.propagate = False

MAX_MESSAGE_BYTES = 16 * 1024 * 1024


class WebsocketProvider:
    """One vendor session over one websocket. Subclasses supply the wire format."""

    name: str
    model: str
    capabilities: Capabilities

    def __init__(self, api_key: str, url: str, connect_timeout: float) -> None:
        self._api_key = api_key
        self._url = url
        self._connect_timeout = connect_timeout
        self._ws: ClientConnection | None = None
        self._queue: asyncio.Queue[VoiceEvent] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._closing = False
        self._finished = False
        self._closed_delivered = False
        self._last_error: ProviderError | None = None

    # Subclass hooks

    def _request(self) -> tuple[str, dict[str, str]]:
        """URL and headers for the handshake."""
        return self._url, {}

    async def _handshake(self, ws: ClientConnection, config: SessionConfig) -> None:
        raise NotImplementedError

    async def _handle(self, message: dict[str, Any]) -> None:
        raise NotImplementedError

    async def _farewell(self) -> None:
        """Ask the vendor to end the session, before the socket is closed."""

    def _session_over(self) -> tuple[str, dict[str, Any] | None] | None:
        """(reason, usage) once the vendor has formally ended the session."""
        return None

    def _clean_close(self, code: int | None) -> bool:
        return code == 1000

    # Connection

    async def connect(self, config: SessionConfig) -> None:
        """Open the session and return once it accepts audio."""
        if self._ws is not None or self._closing or self._finished:
            raise ProviderConnectError(f"{self.name}: a provider can only be connected once")
        ws: ClientConnection | None = None
        failure: str | None = None
        ready = False
        try:
            try:
                async with asyncio.timeout(self._connect_timeout):
                    url, headers = self._request()
                    ws = await connect(
                        url,
                        additional_headers=headers,
                        max_size=MAX_MESSAGE_BYTES,
                        open_timeout=None,
                        ping_interval=10,
                        ping_timeout=10,
                        close_timeout=1,
                        logger=_wire_log,
                    )
                    await self._handshake(ws, config)
            except TimeoutError:
                failure = f"timed out after {self._connect_timeout:g} s"
            except Exception as exc:
                failure = self._describe(exc)
            if failure is None and self._closing:
                failure = "closed while connecting"
            ready = failure is None
        finally:
            if not ready:
                self._finish("connect_failed")
                if ws is not None:
                    await ws.close()
        # Raised outside the except block so the original error, which may hold the URL,
        # is not chained to this one.
        if failure is not None:
            raise ProviderConnectError(f"{self.name}: {failure}")
        self._ws = ws
        self._reader = asyncio.create_task(self._read(ws))

    def _describe(self, exc: Exception) -> str:
        if isinstance(exc, ProviderConnectError):
            return str(exc)
        if isinstance(exc, InvalidStatus):
            return f"handshake rejected with HTTP {exc.response.status_code}"
        if isinstance(exc, ConnectionClosed):
            if exc.rcvd is None:
                return "connection dropped during setup"
            reason = self._redact(exc.rcvd.reason)
            return f"vendor closed during setup ({exc.rcvd.code} {reason})"
        return f"connection failed ({type(exc).__name__})"

    def _redact(self, text: object) -> str:
        value = str(text)
        return value.replace(self._api_key, "***") if self._api_key else value

    def _vendor_error(self, error: object) -> ProviderError:
        info = error if isinstance(error, dict) else {}
        code = info.get("code") or info.get("status") or "vendor_error"
        return ProviderError(self._redact(code), self._redact(info.get("message", "")), False)

    async def _recv_json(self, ws: ClientConnection) -> dict[str, Any]:
        """Next well-formed message, used during the handshake."""
        while True:
            message = self._parse(await ws.recv())
            if message is not None:
                return message

    def _parse(self, raw: str | bytes) -> dict[str, Any] | None:
        try:
            message = json.loads(raw)
        except (ValueError, RecursionError):
            log.debug("%s: ignoring a message that is not JSON", self.name)
            return None
        return message if isinstance(message, dict) else None

    async def _send(self, message: dict[str, Any], ws: ClientConnection | None = None) -> None:
        ws = ws or self._ws
        if ws is None or self._finished:
            return
        try:
            await ws.send(json.dumps(message))
        except ConnectionClosed:
            pass  # the reader reports the drop

    # Events

    async def _read(self, ws: ClientConnection) -> None:
        dropped = False
        try:
            while self._session_over() is None:
                message = self._parse(await ws.recv())
                if message is None:
                    continue
                try:
                    await self._handle(message)
                except Exception as exc:
                    log.warning("%s: bad message skipped (%s)", self.name, type(exc).__name__)
        except ConnectionClosed:
            dropped = not self._clean_close(ws.close_code)
        except Exception as exc:
            log.error("%s: reader failed (%s)", self.name, type(exc).__name__)
            dropped = True
        finally:
            self._finish_from_reader(dropped)
        await ws.close()

    def _finish_from_reader(self, dropped: bool) -> None:
        over = self._session_over()
        if over is not None:
            self._finish(*over)
        elif self._closing:
            self._finish("client_close")
        elif dropped or self._last_error is not None:
            last = self._last_error
            code = last.code if last else "connection_lost"
            text = last.message if last else "the vendor connection dropped"
            self._finish("connection_lost", error=ProviderError(code, text, True))
        else:
            self._finish("vendor_closed")

    def _emit(self, event: VoiceEvent) -> None:
        if not self._finished:
            self._queue.put_nowait(event)

    def _finish(
        self,
        reason: str,
        usage: dict[str, Any] | None = None,
        error: ProviderError | None = None,
    ) -> None:
        if self._finished:
            return
        if error is not None:
            self._emit(error)
        self._emit(Closed(reason, usage))
        self._finished = True

    async def events(self) -> AsyncIterator[VoiceEvent]:
        """Yield until the session ends. The last event is always Closed."""
        while not self._closed_delivered:
            event = await self._queue.get()
            self._closed_delivered = isinstance(event, Closed)
            yield event

    async def close(self) -> None:
        """Idempotent, and safe while another task is iterating events()."""
        self._closing = True
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._close_task)

    async def _shutdown(self) -> None:
        reason = "client_close"
        reader = self._reader
        if reader is not None and not reader.done():
            try:
                await self._farewell()
            except TimeoutError:
                reason = "close_timeout"
                # Settle the outcome before closing the socket wakes the reader.
                reader.cancel()
                self._finish(reason)
        if self._ws is not None:
            await self._ws.close()
        if reader is not None:
            await asyncio.wait([reader])
        self._finish(reason)


@dataclass
class _Response:
    """Tool calls belonging to one backend response."""

    id: str | None
    pending: set[str] = field(default_factory=set)
    has_calls: bool = False
    completed: bool = False
    done: bool = False  # continued or abandoned


class GptLiveProvider(WebsocketProvider):
    name = "gpt_live"
    capabilities = Capabilities(full_duplex=True, emits_interrupted=False)

    def __init__(
        self,
        api_key: str,
        *,
        model: str,
        voice: str,
        speech_eagerness: str,
        backend_model: str,
        url: str = "wss://api.openai.com/v1/live/sessions",
        connect_timeout: float = 10.0,
        close_timeout: float = 15.0,
    ) -> None:
        super().__init__(api_key, url, connect_timeout)
        self.model = model
        self._voice = voice
        self._eagerness = speech_eagerness
        self._backend_model = backend_model
        self._close_timeout = close_timeout
        self._event_ids = itertools.count(1)
        self._closed_message: tuple[str, dict[str, Any] | None] | None = None
        self._current: dict[str | None, _Response] = {}  # by delegation_id
        self._responses: dict[str, _Response] = {}  # by response.id
        self._calls: dict[str, _Response] = {}  # unanswered call_id
        self._seen_calls: set[str] = set()

    def _request(self) -> tuple[str, dict[str, str]]:
        return self._url, {"Authorization": f"Bearer {self._api_key}"}

    def _event(self, kind: str, **fields: Any) -> dict[str, Any]:
        return {"type": kind, "event_id": f"evt_{next(self._event_ids)}", **fields}

    def _session(self, config: SessionConfig) -> dict[str, Any]:
        tools = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
                # Strict is the default and makes the model fill every field, so it invents
                # details the caller never gave.
                "strict": False,
            }
            for tool in config.tools
        ]
        return {
            "model": self.model,
            "instructions": config.live_instructions,
            "speech_eagerness": self._eagerness,
            "store": False,
            "audio": {
                "format": {"type": "audio/pcmu", "rate": 8000},
                "output": {"voice": self._voice},
            },
            "input": [
                {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": config.greeting_instruction}],
                }
            ],
            "delegation": {
                "type": "responses",
                "responses": {
                    "model": self._backend_model,
                    "instructions": config.backend_instructions,
                    "tools": tools,
                    "tool_choice": "auto",
                    "reasoning": {"effort": "low"},  # the caller is waiting
                },
            },
        }

    async def _handshake(self, ws: ClientConnection, config: SessionConfig) -> None:
        await self._send(self._event("session.start", session=self._session(config)), ws)
        while True:
            message = await self._recv_json(ws)
            kind = message.get("type")
            if kind == "session.started":
                return
            if kind == "error":
                error = self._vendor_error(message.get("error"))
                raise ProviderConnectError(f"vendor error {error.code}: {error.message}")

    async def send_audio(self, pcm: bytes) -> None:
        if self._closing:
            return
        audio = base64.b64encode(pcm16_to_mulaw(pcm)).decode()
        await self._send({"type": "session.input_audio.append", "audio": audio})

    async def _handle(self, message: dict[str, Any]) -> None:
        kind = message.get("type")
        if kind == "session.output_audio.delta":
            self._emit(AudioOut(mulaw_to_pcm16(base64.b64decode(message["delta"]))))
        elif kind in ("session.input_transcript.delta", "session.output_transcript.delta"):
            speaker = "caller" if kind == "session.input_transcript.delta" else "agent"
            self._emit(
                Transcript(
                    speaker, message["delta"], message.get("start_ms"), message.get("end_ms")
                )
            )
        elif kind == "response.event":
            await self._handle_response(message.get("delegation_id"), message["event"])
        elif kind == "session.closed":
            usage = message.get("usage")
            self._closed_message = (
                self._redact(message.get("reason") or "session_closed"),
                usage if isinstance(usage, dict) else None,
            )
        elif kind == "error":
            error = self._vendor_error(message.get("error"))
            log.warning("gpt_live: vendor error %s", error.code)
            if error.code != "responses_validation_failed":
                self._last_error = error
            self._emit(error)
        else:
            log.debug("gpt_live: ignoring event type %r", kind)

    async def _handle_response(self, delegation_id: str | None, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "response.created":
            response = _Response(event["response"]["id"])
            self._current[delegation_id] = response
            self._responses[response.id] = response
        elif kind == "response.output_item.done":
            item = event["item"]
            if item.get("type") == "function_call":
                await self._handle_call(delegation_id, item)
        elif kind in ("response.completed", "response.failed", "response.incomplete"):
            response_id = (event.get("response") or {}).get("id")
            response = self._responses.pop(response_id, None) or self._current.get(delegation_id)
            if response is None or response.id not in (response_id, None):
                return
            if self._current.get(delegation_id) is response:
                del self._current[delegation_id]
            if kind == "response.completed":
                response.completed = True
                await self._continue_if_ready(response)
            else:
                response.done = True
                for call_id in response.pending:
                    self._calls.pop(call_id, None)

    async def _handle_call(self, delegation_id: str | None, item: dict[str, Any]) -> None:
        call_id, name = item["call_id"], item["name"]
        if call_id in self._seen_calls:
            return
        response = self._current.get(delegation_id)
        if response is None:
            response = self._current[delegation_id] = _Response(None)
        self._seen_calls.add(call_id)
        response.pending.add(call_id)
        response.has_calls = True
        self._calls[call_id] = response
        try:
            arguments = json.loads(item.get("arguments") or "{}")
        except (ValueError, TypeError, RecursionError):
            arguments = None
        if isinstance(arguments, dict):
            self._emit(ToolCall(call_id, name, arguments))
        else:
            await self.send_tool_result(call_id, {"error": "arguments were not a JSON object"})

    async def send_tool_result(self, call_id: str, result: dict[str, Any]) -> None:
        response = self._calls.pop(call_id, None)
        if response is None or self._closing:
            return
        output = json.dumps(result, ensure_ascii=False, default=str)
        item = {"type": "function_call_output", "call_id": call_id, "output": output}
        await self._send(self._event("response.item.create", item=item))
        # Only now is the call answered: response.create must follow every output.
        response.pending.discard(call_id)
        await self._continue_if_ready(response)

    async def _continue_if_ready(self, response: _Response) -> None:
        if response.done or not response.completed or response.pending or not response.has_calls:
            return
        response.done = True
        await self._send(self._event("response.create"))

    async def _farewell(self) -> None:
        assert self._reader is not None
        async with asyncio.timeout(self._close_timeout):
            await self._send(self._event("session.close"))
            await asyncio.wait([self._reader])

    def _session_over(self) -> tuple[str, dict[str, Any] | None] | None:
        return self._closed_message

    def _clean_close(self, code: int | None) -> bool:
        return False  # a GPT-Live session ends with session.closed, never just a close frame
