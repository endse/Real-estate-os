"""Google Gemini Live adapter. Wire format: docs/voice-protocols.md.

The API key is part of the URL, so the URL must never be logged or put in an exception.
"""

import asyncio
import base64
import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from websockets.asyncio.client import ClientConnection

from app.voice.audio import StreamResampler
from app.voice.providers.base import (
    SAMPLE_RATE,
    AudioOut,
    Capabilities,
    Interrupted,
    ProviderError,
    SessionConfig,
    ToolCall,
    Transcript,
)
from app.voice.providers.errors import ProviderConnectError
from app.voice.providers.gpt_live import WebsocketProvider

log = logging.getLogger(__name__)

_URL = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
_INPUT_RATE = 16000
_OUTPUT_RATE = 24000
# The model answers the first result it gets. It often saves details and searches in two messages
# about 40 ms apart, and with only "saved" to go on it made up homes. So that result waits a little.
_SAVE = "save_caller_details"
_SAVE_HOLD_S = 0.2


@dataclass
class _ToolBatch:
    """Collects the results of calls made together, or right after a save, into one toolResponse."""

    order: list[str]
    pending: set[str]
    responses: dict[str, dict[str, Any]] = field(default_factory=dict)


class GeminiLiveProvider(WebsocketProvider):
    name = "gemini_live"
    capabilities = Capabilities(
        full_duplex=False,
        emits_interrupted=True,
        supports_instructions=True,
        supports_notes=True,
        accepts_turn_end=True,
    )

    def __init__(
        self,
        api_key: str,
        *,
        model: str,
        voice: str,
        language: str,
        silence_ms: int,
        start_sensitivity: str = "LOW",
        end_sensitivity: str = "LOW",
        temperature: float | None = None,
        url: str = _URL,
        connect_timeout: float = 10.0,
    ) -> None:
        super().__init__(api_key, url, connect_timeout)
        self.model = model
        self._voice = voice
        self._language = language
        self._silence_ms = silence_ms
        self._start_sensitivity = start_sensitivity
        self._end_sensitivity = end_sensitivity
        self._temperature = temperature
        self._upsampler = StreamResampler(SAMPLE_RATE, _INPUT_RATE)
        self._downsampler = StreamResampler(_OUTPUT_RATE, SAMPLE_RATE)
        self._calls: dict[str, str] = {}  # unanswered call id -> function name
        self._batches: dict[str, _ToolBatch] = {}  # unanswered call id -> its batch
        self._open_batch: _ToolBatch | None = None  # only saves, not sent yet: the next call joins
        self._held: set[asyncio.Task] = set()

    def _request(self) -> tuple[str, dict[str, str]]:
        separator = "&" if "?" in self._url else "?"
        return f"{self._url}{separator}key={quote(self._api_key, safe='')}", {}

    def _setup(self, config: SessionConfig) -> dict[str, Any]:
        instructions = (
            config.single_model_instructions
            or f"{config.live_instructions}\n\n{config.backend_instructions}"
        )
        generation: dict[str, Any] = {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self._voice}},
                "languageCode": self._language,
            },
        }
        if self._temperature is not None:
            generation["temperature"] = self._temperature
        setup: dict[str, Any] = {
            "model": f"models/{self.model}",
            "generationConfig": generation,
            "systemInstruction": {"parts": [{"text": instructions}]},
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "realtimeInputConfig": {
                "automaticActivityDetection": {
                    "startOfSpeechSensitivity": f"START_SENSITIVITY_{self._start_sensitivity}",
                    "endOfSpeechSensitivity": f"END_SENSITIVITY_{self._end_sensitivity}",
                    "silenceDurationMs": self._silence_ms,
                    "prefixPaddingMs": 300,
                }
            },
            "contextWindowCompression": {"slidingWindow": {}},
        }
        if config.tools:
            declarations = [
                {"name": t.name, "description": t.description, "parameters": t.parameters}
                for t in config.tools
            ]
            setup["tools"] = [{"functionDeclarations": declarations}]
        return {"setup": setup}

    async def _handshake(self, ws: ClientConnection, config: SessionConfig) -> None:
        await self._send(self._setup(config), ws)
        while True:
            message = await self._recv_json(ws)
            if "setupComplete" in message:
                break
            if "error" in message:
                error = self._vendor_error(message["error"])
                raise ProviderConnectError(f"vendor error {error.code}: {error.message}")
        # Gemini only speaks first if prompted.
        await self._send({"realtimeInput": {"text": config.greeting_instruction}}, ws)

    async def send_instruction(self, text: str) -> None:
        if not (self._closing or self._finished or self._ws is None):
            await self._send({"realtimeInput": {"text": text}})

    async def send_note(self, text: str) -> None:
        # realtimeInput text always gets a spoken reply; an unfinished clientContent turn does not.
        if not (self._closing or self._finished or self._ws is None):
            turn = {"role": "user", "parts": [{"text": text}]}
            await self._send({"clientContent": {"turns": [turn], "turnComplete": False}})

    async def end_turn(self) -> None:
        if not (self._closing or self._finished or self._ws is None):
            await self._send({"realtimeInput": {"audioStreamEnd": True}})

    async def send_audio(self, pcm: bytes) -> None:
        if self._closing or self._finished or self._ws is None:
            return
        upsampled = self._upsampler.process(pcm)
        if upsampled:
            audio = {
                "data": base64.b64encode(upsampled).decode(),
                "mimeType": f"audio/pcm;rate={_INPUT_RATE}",
            }
            await self._send({"realtimeInput": {"audio": audio}})

    async def _handle(self, message: dict[str, Any]) -> None:
        known = False
        content = message.get("serverContent")
        if isinstance(content, dict):
            known = True
            self._handle_content(content)
        if "toolCall" in message:
            known = True
            calls = message["toolCall"]["functionCalls"]
            batch = self._open_batch or _ToolBatch(order=[], pending=set())
            # Anything but a save may be slow, and a later call must not wait for it.
            only_saves = all(call["name"] == _SAVE for call in calls)
            self._open_batch = batch if only_saves else None
            batch.order += [call["id"] for call in calls]
            batch.pending |= {call["id"] for call in calls}
            for call in calls:
                self._batches[call["id"]] = batch
            for call in calls:
                await self._handle_call(call)
        if "toolCallCancellation" in message:
            known = True
            await self._handle_cancellation(message["toolCallCancellation"]["ids"])
        if "goAway" in message:
            known = True
            log.warning("gemini_live: vendor warned it will disconnect (goAway)")
        if "error" in message:
            known = True
            self._last_error = self._vendor_error(message["error"])
            log.warning("gemini_live: vendor error %s", self._last_error.code)
            self._emit(self._last_error)
        if not known:
            log.debug("gemini_live: ignoring message with keys %s", sorted(message))

    async def _handle_cancellation(self, ids: list[str]) -> None:
        affected: list[_ToolBatch] = []
        for call_id in ids:
            self._calls.pop(call_id, None)
            batch = self._batches.pop(call_id, None)
            if batch is not None:
                batch.pending.discard(call_id)
                if batch not in affected:
                    affected.append(batch)
        for batch in affected:
            await self._flush_batch(batch)

    def _handle_content(self, content: dict[str, Any]) -> None:
        if content.get("interrupted"):
            self._downsampler.reset()
            self._emit(Interrupted())
        for part in (content.get("modelTurn") or {}).get("parts") or []:
            data = (part.get("inlineData") or {}).get("data")
            if data:
                pcm = self._downsampler.process(base64.b64decode(data))
                if pcm:
                    self._emit(AudioOut(pcm))
        for key, speaker in (("inputTranscription", "caller"), ("outputTranscription", "agent")):
            text = (content.get(key) or {}).get("text")
            if text:
                self._emit(Transcript(speaker, text))

    async def _handle_call(self, call: dict[str, Any]) -> None:
        call_id, name = call["id"], call["name"]
        arguments = call.get("args", {})
        self._calls[call_id] = name
        if isinstance(arguments, dict):
            self._emit(ToolCall(call_id, name, arguments))
        else:
            await self.send_tool_result(call_id, {"error": "arguments were not a JSON object"})

    async def send_tool_result(self, call_id: str, result: dict[str, Any]) -> None:
        name = self._calls.pop(call_id, None)
        batch = self._batches.pop(call_id, None)
        if name is None or self._closing:
            return
        response: dict[str, Any] = {"id": call_id, "name": name, "response": {"result": result}}
        if name == "end_call":
            response["scheduling"] = "SILENT"  # or it says goodbye a second time
        if batch is None:
            await self._send({"toolResponse": {"functionResponses": [response]}})
            return
        batch.pending.discard(call_id)
        batch.responses[call_id] = response
        if not batch.pending and all(r["name"] == _SAVE for r in batch.responses.values()):
            task = asyncio.create_task(self._flush_later(batch), name="held-tool-result")
            self._held.add(task)
            task.add_done_callback(self._held.discard)
            return
        await self._flush_batch(batch)

    async def _flush_later(self, batch: _ToolBatch) -> None:
        await asyncio.sleep(_SAVE_HOLD_S)
        try:
            await self._flush_batch(batch)
        except Exception as exc:  # nobody awaits this task
            self._emit(ProviderError("tool_result_failed", type(exc).__name__, True))

    async def close(self) -> None:
        for task in self._held:
            task.cancel()
        await super().close()

    async def _flush_batch(self, batch: _ToolBatch) -> None:
        if batch.pending:
            return
        if self._open_batch is batch:
            self._open_batch = None
        if not batch.responses or self._closing:
            return
        ordered = [batch.responses[cid] for cid in batch.order if cid in batch.responses]
        batch.responses.clear()
        await self._send({"toolResponse": {"functionResponses": ordered}})
