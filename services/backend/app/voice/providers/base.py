"""Provider-neutral voice interface. Audio here is always PCM16 LE mono 8 kHz."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

SAMPLE_RATE = 8000
FRAME_MS = 20
FRAME_BYTES = 320


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema


@dataclass(frozen=True)
class SessionConfig:
    live_instructions: str  # how to talk (dual-model providers)
    backend_instructions: str  # how to use tools (dual-model providers)
    greeting_instruction: str
    tools: list[ToolSpec] = field(default_factory=list)
    single_model_instructions: str = ""  # cohesive prompt for single-model providers


@dataclass(frozen=True)
class Capabilities:
    full_duplex: bool  # can listen while speaking
    emits_interrupted: bool  # tells us when to drop queued audio
    supports_instructions: bool = False  # accepts mid-call send_instruction()
    supports_notes: bool = False  # accepts send_note(), which does not make the agent speak
    accepts_turn_end: bool = False  # accepts end_turn()


@dataclass(frozen=True)
class AudioOut:
    pcm: bytes


@dataclass(frozen=True)
class Interrupted:
    pass


@dataclass(frozen=True)
class Transcript:
    """A fragment, not a full turn. Times are ms from session start when the vendor gives them."""

    speaker: Literal["caller", "agent"]
    text: str
    start_ms: int | None = None
    end_ms: int | None = None


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ProviderError:
    code: str
    message: str
    fatal: bool


@dataclass(frozen=True)
class Closed:
    reason: str
    usage: dict[str, Any] | None = None


VoiceEvent = AudioOut | Interrupted | Transcript | ToolCall | ProviderError | Closed


class VoiceProvider(Protocol):
    name: str
    model: str
    capabilities: Capabilities

    async def connect(self, config: SessionConfig) -> None:
        """Return once the session accepts audio. Raise on failure."""

    async def send_audio(self, pcm: bytes) -> None: ...

    def events(self) -> AsyncIterator[VoiceEvent]:
        """Yield until the session ends. The last event is always Closed."""

    async def send_instruction(self, text: str) -> None:
        """Prompt the agent to speak. Only called if capabilities.supports_instructions."""

    async def send_note(self, text: str) -> None:
        """Tell the agent something for its next turn, without prompting it to speak.

        Only called if capabilities.supports_notes, while neither side is talking.
        """

    async def end_turn(self) -> None:
        """The caller has finished: answer now. Only called if capabilities.accepts_turn_end."""

    async def send_tool_result(self, call_id: str, result: dict[str, Any]) -> None: ...

    async def close(self) -> None:
        """Idempotent."""
