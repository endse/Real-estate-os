"""FastAPI entry point: the Exotel websocket and, for local testing, a browser phone."""

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse, Response
from starlette.requests import HTTPConnection, Request

from app.settings import Settings, get_settings
from app.tools.registry import ToolRegistry
from app.voice import exotel
from app.voice.providers import base
from app.voice.session import CallSession

logger = logging.getLogger(__name__)

START_TIMEOUT_S = 5.0
DEV_PAGE = Path(__file__).parent / "static" / "dev_talk.html"
DEV_BASE_URL = "http://localhost:8080"

ProviderFactory = Callable[[Settings], base.VoiceProvider]


def _default_factory(settings: Settings) -> base.VoiceProvider:
    from app.voice.providers.factory import create_provider

    return create_provider(settings)


def _authorised(header: str, settings: Settings) -> bool:
    user = settings.exotel_ws_user
    password = settings.exotel_ws_password
    if not user or not password or not password.get_secret_value():
        return False
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        given = base64.b64decode(encoded.strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    expected = f"{user}:{password.get_secret_value()}".encode()
    return hmac.compare_digest(hashlib.sha256(given).digest(), hashlib.sha256(expected).digest())


async def _wait_for_start(websocket: WebSocket) -> exotel.Start | None:
    while True:
        frame = await websocket.receive()
        if frame["type"] == "websocket.disconnect":
            return None
        message = exotel.parse_message(frame.get("text") or frame.get("bytes") or "")
        if isinstance(message, exotel.Start):
            return message
        if isinstance(message, exotel.Stop):
            return None


def create_app(
    settings: Settings | None = None,
    provider_factory: ProviderFactory = _default_factory,
    clock: Callable[[], float] = time.monotonic,
    start_timeout_s: float = START_TIMEOUT_S,
) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    tools = ToolRegistry()

    async def handle_call(websocket: WebSocket) -> None:
        await websocket.accept()
        try:
            start = await asyncio.wait_for(_wait_for_start(websocket), start_timeout_s)
        except TimeoutError:
            return await websocket.close(code=1008, reason="no start message")
        if start is None:
            return await _close(websocket, 1000, "ended before start")
        if start.sample_rate != base.SAMPLE_RATE:
            return await _close(websocket, 1003, "sample rate must be 8000")
        try:
            provider = provider_factory(settings)
        except Exception as exc:
            logger.error("could not create voice provider (%s)", type(exc).__name__)
            return await _close(websocket, 1011, "voice provider unavailable; check settings")
        await CallSession(websocket, start, provider, tools, settings, clock=clock).run()

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.websocket("/ws/telephony/exotel")
    async def telephony(websocket: WebSocket) -> None:
        if not _authorised(websocket.headers.get("authorization", ""), settings):
            return await websocket.close(code=1008)  # before accept: the handshake is refused
        await handle_call(websocket)

    if settings.dev_client:
        token = secrets.token_urlsafe(24)
        app.state.dev_token = token
        logger.warning("Dev phone: %s/dev/talk?token=%s", DEV_BASE_URL, token)

        def allowed(connection: HTTPConnection) -> bool:
            # A proxy or tunnel header means the request did not come from this machine.
            if {"x-forwarded-for", "cf-connecting-ip"} & set(connection.headers.keys()):
                return False
            given = connection.query_params.get("token", "")
            return hmac.compare_digest(given.encode(), token.encode())

        async def dev_page(request: Request) -> Response:
            if not allowed(request):
                return PlainTextResponse("Forbidden", status_code=403)
            headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
            return FileResponse(DEV_PAGE, media_type="text/html", headers=headers)

        app.add_route("/dev/talk", dev_page, methods=["GET"])

        @app.websocket("/dev/ws")
        async def dev_ws(websocket: WebSocket) -> None:
            if not allowed(websocket):
                return await websocket.close(code=1008)
            await handle_call(websocket)

    return app


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except (RuntimeError, WebSocketDisconnect):
        pass  # already closed by the other side


app = create_app()
