"""A local websocket server standing in for a voice vendor."""

import asyncio
import json
import logging
from typing import Any

from websockets.asyncio.server import ServerConnection, serve

from app.voice.providers.base import SessionConfig, ToolSpec

# The fake's own logs show the request path; only the client's logs are under test.
quiet = logging.getLogger("tests.fake_vendor")
quiet.setLevel(logging.CRITICAL + 1)
quiet.propagate = False

CONFIG = SessionConfig(
    live_instructions="talk nicely",
    backend_instructions="use the tools",
    greeting_instruction="greet the caller",
    tools=[ToolSpec("find_units", "Find units", {"type": "object", "properties": {}})],
)


class FakeVendor:
    """Records what the client sends; replies to the first message with `ack`."""

    def __init__(self, ack: dict[str, Any] | None) -> None:
        self.ack = ack
        self.received: asyncio.Queue[Any] = asyncio.Queue()
        self.path = ""
        self.headers: Any = None
        self._connection: ServerConnection | None = None

    async def __aenter__(self) -> "FakeVendor":
        self._server = await serve(self._serve, "127.0.0.1", 0, close_timeout=1, logger=quiet)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/live"
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _serve(self, connection: ServerConnection) -> None:
        self._connection = connection
        self.path = connection.request.path
        self.headers = connection.request.headers
        first = True
        async for raw in connection:
            self.received.put_nowait(json.loads(raw))
            if first and self.ack is not None:
                await self.send(self.ack)
            first = False

    async def next(self) -> Any:
        return await asyncio.wait_for(self.received.get(), 2)

    async def send(self, *messages: Any) -> None:
        for message in messages:
            raw = message if isinstance(message, str | bytes) else json.dumps(message)
            await self._connection.send(raw)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        await self._connection.close(code, reason)

    def drop(self) -> None:
        self._connection.transport.abort()


async def next_event(events: Any) -> Any:
    return await asyncio.wait_for(anext(events), 2)


async def rest(events: Any) -> list[Any]:
    async with asyncio.timeout(2):
        return [event async for event in events]
