"""FastAPI entry point: the Exotel websocket and, for local testing, a browser phone."""

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from sqlalchemy import text
from starlette.requests import HTTPConnection, Request

from app.db import Database
from app.domain import browser_calls, callbacks
from app.settings import Settings, get_settings
from app.tools.call_tools import CallTools
from app.tools.registry import ToolRegistry
from app.voice import call_store, exotel
from app.voice.providers import base
from app.voice.session import CallSession
from app.voice.turn_detector import turn_scorer

logger = logging.getLogger(__name__)

START_TIMEOUT_S = 5.0
SETUP_TIMEOUT_S = 5.0
DEV_PAGE = Path(__file__).parent / "static" / "dev_talk.html"
DEV_BASE_URL = "http://localhost:8090"

_URL_TOKEN = re.compile(r"""(?i)\b((?:cb|bc)=)[^&\s"']+""")


class _HideTokens(logging.Filter):
    """The web server logs each websocket's path, and ours can carry a call token."""

    def filter(self, record: logging.LogRecord) -> bool:
        def clean(value: object) -> object:
            return _URL_TOKEN.sub(r"\1***", value) if isinstance(value, str) else value

        record.msg = clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(map(clean, record.args))
        return True


_HIDE_TOKENS = _HideTokens()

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
    database: Database | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> FastAPI:
    """Without a database (none passed, DATABASE_URL unset) calls use sample data and JSON logs.

    A database passed in belongs to the caller and is not disposed of here.
    """
    settings = settings or get_settings()
    url = settings.database_url.get_secret_value() if settings.database_url else ""
    owned = Database(url) if database is None and url else None
    database = database or owned

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if settings.voice_provider == "gemini_live":
            await asyncio.to_thread(turn_scorer, settings)  # not during the first call
        try:
            yield
        finally:
            if owned:
                await owned.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    tools = ToolRegistry()
    for name in ("uvicorn.error", "uvicorn.access"):
        logging.getLogger(name).addFilter(_HIDE_TOKENS)  # added once, however often called

    async def handle_call(
        websocket: WebSocket, dev: bool = False, answer: bool = False, browser: bool = False
    ) -> None:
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
        if browser:
            return await handle_browser_call(websocket, start, provider)
        # Anything that looks like a callback is one or nothing: never an inbound call.
        outbound = answer or "cb" in start.custom_parameters or "cb" in websocket.query_params
        if database is None:
            if outbound:
                return await _close(websocket, 1008, "callback refused")
            await CallSession(websocket, start, provider, tools, settings, clock=clock).run()
        else:
            await handle_stored_call(websocket, start, provider, database, dev, outbound, answer)

    async def handle_stored_call(
        websocket: WebSocket,
        start: exotel.Start,
        provider: base.VoiceProvider,
        database: Database,
        dev: bool,
        outbound: bool,
        answer: bool,
    ) -> None:
        if dev:
            # The browser phone has no real numbers, and every visit to it is a new call.
            start = replace(
                start,
                to_number=settings.dev_line,
                from_number=settings.dev_caller or f"+919800{secrets.randbelow(10**6):06d}",
                call_sid=f"dev-{uuid.uuid4().hex}",
            )
        call = dict(
            telephony_provider="dev" if dev else "exotel",
            voice_provider=provider.name,
            voice_model=provider.model,
            now=now(),
        )
        if not outbound:
            opening = call_store.open_call(database, start, **call)
        elif answer:
            opening = call_store.open_callback_call(
                database, start, dev_line=settings.dev_line, **call
            )
        else:
            token = start.custom_parameters.get("cb")
            opening = call_store.open_callback_call(database, start, token=token, **call)
        try:
            opened = await asyncio.wait_for(opening, SETUP_TIMEOUT_S)
        except call_store.CallbackRefused:
            logger.warning("refused a callback connection")
            return await _close(websocket, 1008, "callback refused")
        except call_store.UnknownLine:
            logger.warning("refused a call to unknown line %s", exotel.mask_number(start.to_number))
            return await _close(websocket, 1008, "unknown line")
        except call_store.CallAlreadyEnded:
            return await _close(websocket, 1008, "call already ended")
        except Exception as exc:
            logger.error("could not set up the call (%s)", type(exc).__name__)
            return await _close(websocket, 1011, "call setup failed")
        await run_session(websocket, start, provider, database, opened, settings)

    async def handle_browser_call(
        websocket: WebSocket, start: exotel.Start, provider: base.VoiceProvider
    ) -> None:
        """The route exists only with a database."""
        if "cb" in start.custom_parameters or "cb" in websocket.query_params:
            return await _close(websocket, 1008, "call refused")
        try:
            opened = await asyncio.wait_for(
                call_store.open_browser_call(
                    database,
                    token=start.custom_parameters.get("bc"),
                    voice_provider=provider.name,
                    voice_model=provider.model,
                    now=now(),
                ),
                SETUP_TIMEOUT_S,
            )
        except call_store.BrowserCallRefused:
            logger.warning("refused a browser call")
            return await _close(websocket, 1008, "call refused")
        except Exception as exc:
            logger.error("could not set up the call (%s)", type(exc).__name__)
            return await _close(websocket, 1011, "call setup failed")
        # What the browser says about numbers and call ids counts for nothing.
        start = replace(start, from_number=None, to_number=None, call_sid=f"browser-{uuid.uuid4()}")
        try:
            await websocket.send_json({"event": "call", "call_id": str(opened.call_id)})
        except (RuntimeError, WebSocketDisconnect):
            pass  # already gone: the session sees that and closes the record
        limit = min(settings.max_call_seconds, browser_calls.MAX_CALL_SECONDS)
        limited = settings.model_copy(update={"max_call_seconds": limit})
        await run_session(websocket, start, provider, database, opened, limited)

    async def run_session(
        websocket: WebSocket,
        start: exotel.Start,
        provider: base.VoiceProvider,
        database: Database,
        opened: call_store.OpenedCall,
        call_settings: Settings,
    ) -> None:
        call_tools = CallTools(
            database,
            opened.org_id,
            opened.call_id,
            opened.lead_id,
            opened.caller_lead_id,
            outbound_mode=call_settings.outbound_mode,
            context=opened.context,
        )
        await CallSession(
            websocket,
            start,
            provider,
            call_tools,
            call_settings,
            clock=clock,
            context=opened.context,
            save=partial(call_store.save_call, database, opened),
            call_id=opened.call_id.hex,
            recording_path=f"recordings/{opened.org_id}/{opened.call_id}.wav",
        ).run()

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.websocket("/ws/telephony/exotel")
    async def telephony(websocket: WebSocket) -> None:
        if not _authorised(websocket.headers.get("authorization", ""), settings):
            return await websocket.close(code=1008)  # before accept: the handshake is refused
        await handle_call(websocket)

    if settings.browser_call_url and database is not None:

        @app.websocket("/ws/browser")
        async def browser_ws(websocket: WebSocket) -> None:
            if websocket.headers.get("origin", "").lower() not in settings.allowed_origins:
                return await websocket.close(code=1008)  # before accept
            await handle_call(websocket, browser=True)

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
            answer = "answer" in websocket.query_params
            if answer and settings.outbound_mode != "dev":
                return await websocket.close(code=1008)
            await handle_call(websocket, dev=True, answer=answer)

        if settings.outbound_mode == "dev" and database is not None:

            async def dev_callback(request: Request) -> Response:
                """Whether a callback is ringing for the dev line's organisation."""
                if not allowed(request):
                    return PlainTextResponse("Forbidden", status_code=403)
                async with database.anonymous() as connection:
                    org_id = await connection.scalar(
                        text("SELECT org_for_line(:line)"),
                        {"line": call_store.dialled_line(settings.dev_line)},
                    )
                ringing = None
                if org_id is not None:
                    async with database.tenant(org_id) as connection:
                        ringing = await callbacks.ringing_attempt(connection, org_id, now())
                return JSONResponse(
                    {"ringing": ringing is not None}, headers={"Cache-Control": "no-store"}
                )

            app.add_route("/dev/callback", dev_callback, methods=["GET"])

    return app


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason)
    except (RuntimeError, WebSocketDisconnect):
        pass  # already closed by the other side


app = create_app()
