"""Fakes shared by the voice tests. No network and no real vendors."""

import asyncio
import base64
import json

import numpy as np
from sqlalchemy import text

from app.settings import Settings
from app.voice import exotel
from app.voice.providers import base

CALLER = "+919812345678"
CALLED = "08047111222"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def silence(ms: int) -> bytes:
    return bytes(ms // 20 * 320)


def voice(ms: int) -> bytes:
    """A harmonic buzz that both webrtcvad and the loudness threshold accept as speech."""
    t = np.arange(ms * 8) / 8000
    parts = [(200, 1), (400, 0.8), (600, 0.6), (800, 0.5), (1200, 0.4), (2400, 0.2)]
    signal = sum(a * np.sin(2 * np.pi * f * t) for f, a in parts)
    return (signal / np.abs(signal).max() * 12000).astype("<i2").tobytes()


def frames(pcm: bytes) -> list[bytes]:
    return [pcm[i : i + 320] for i in range(0, len(pcm), 320)]


def media_in(pcm: bytes) -> dict:
    return {"event": "media", "media": {"payload": base64.b64encode(pcm).decode()}}


def start_in(
    sample_rate: str = "8000", caller: str = CALLER, called: str = CALLED, call_sid: str = "CA1"
) -> dict:
    return {
        "event": "start",
        "stream_sid": "MZ1",
        "start": {
            "stream_sid": "MZ1",
            "call_sid": call_sid,
            "account_sid": "AC1",
            "from": caller,
            "to": called,
            "media_format": {"encoding": "base64", "sample_rate": sample_rate},
        },
    }


def start_message(caller: str = CALLER) -> exotel.Start:
    return exotel.parse_message(json.dumps(start_in(caller=caller)))


def settings(tmp_path, **overrides) -> Settings:
    return Settings(_env_file=None, data_dir=str(tmp_path), **overrides)


async def rows(owner, sql: str, **values) -> list:
    """Run SQL as the owner, which sees every organisation. For setup and for checking."""
    async with owner.begin() as connection:
        result = await connection.execute(text(sql), values)
        return result.all() if result.returns_rows else []


async def add_property(owner, org, ref: str = "GA-1", **overrides) -> None:
    values = {
        "name": "Green Acres",
        "city": "Pune",
        "locality": "Baner",
        "price": 9_000_000,
        "published": True,
        "available": True,
        **overrides,
    }
    await rows(
        owner,
        "INSERT INTO properties (org_id, external_ref, name, city, locality, property_type, bhk,"
        " price_inr, published, available) VALUES (:org, :ref, :name, :city, :locality,"
        " 'apartment', 2, :price, :published, :available)",
        org=org.id,
        ref=ref,
        **values,
    )


class FakeWebSocket:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.sent: list[dict] = []
        self.closed: tuple | None = None

    def put(self, message: dict) -> None:
        self.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps(message)})

    def disconnect(self) -> None:
        self.inbox.put_nowait({"type": "websocket.disconnect"})

    async def receive(self) -> dict:
        return await self.inbox.get()

    async def send_text(self, text: str) -> None:
        self.sent.append(json.loads(text))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed = (code, reason)

    def events(self, name: str) -> list[dict]:
        return [m for m in self.sent if m["event"] == name]


class FakeProvider:
    name = "fake"
    model = "fake-1"

    def __init__(
        self,
        emits_interrupted: bool = False,
        connect_error: Exception | None = None,
        supports_instructions: bool | None = None,
        accepts_turn_end: bool = False,
    ):
        self.capabilities = base.Capabilities(
            True,
            emits_interrupted,
            emits_interrupted if supports_instructions is None else supports_instructions,
            supports_notes=emits_interrupted,
            accepts_turn_end=accepts_turn_end,
        )
        self.connect_error = connect_error
        self.config: base.SessionConfig | None = None
        self.audio: list[bytes] = []
        self.results: list[tuple[str, dict]] = []
        self.instructions: list[str] = []
        self.notes: list[str] = []
        self.turns_ended = 0
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def connect(self, config: base.SessionConfig) -> None:
        self.config = config
        if self.connect_error:
            raise self.connect_error

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.append(pcm)

    def emit(self, event) -> None:
        self.queue.put_nowait(event)

    async def events(self):
        while True:
            event = await self.queue.get()
            if isinstance(event, Exception):
                raise event
            yield event
            if isinstance(event, base.Closed):
                return

    async def send_instruction(self, text: str) -> None:
        self.instructions.append(text)

    async def send_note(self, text: str) -> None:
        self.notes.append(text)

    async def end_turn(self) -> None:
        self.turns_ended += 1

    async def send_tool_result(self, call_id: str, result: dict) -> None:
        self.results.append((call_id, result))

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.emit(base.Closed("client", {"tokens": 7}))
