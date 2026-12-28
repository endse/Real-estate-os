"""The CRM API: uv run uvicorn app.api.main:app."""

import logging
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from app.api import (
    auth,
    browser_calls,
    callbacks,
    calls,
    dashboard,
    demo_guide,
    enquiries,
    followups,
    leads,
    org_settings,
    properties,
    property_images,
    visits,
)
from app.db import Database
from app.domain.common import DomainError
from app.settings import Settings, get_settings

logger = logging.getLogger(__name__)

# Add new routers here.
ROUTERS: list[APIRouter] = [
    auth.router,
    leads.router,
    properties.router,
    property_images.router,
    visits.router,
    calls.router,
    followups.router,
    dashboard.router,
    callbacks.router,
    enquiries.router,
    org_settings.router,
    browser_calls.router,
    demo_guide.router,
]

# A page on another site can send a form here with the user's cookie, but cannot add this header.
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "realestate-os"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

STATUS_BY_CODE = {
    "not_found": 404,
    "bad_credentials": 401,
    "forbidden": 403,
    "rate_limited": 429,
    "conflict": 409,
    "slot_taken": 409,
    "already_booked": 409,
    "idempotency_conflict": 409,
    "not_booked": 409,
    "not_open": 409,
    "ai_calls_off": 409,
    "call_under_way": 409,
    "unavailable": 409,
    "do_not_contact": 409,
    "too_many_images": 409,
    "too_large": 413,
}


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def _domain_error(_: Request, error: DomainError) -> JSONResponse:
    return _error(STATUS_BY_CODE.get(error.code, 422), error.code, error.message)


async def _invalid_request(_: Request, error: RequestValidationError) -> JSONResponse:
    # Field names and reasons only: the default response repeats the input, passwords included.
    problems = "; ".join(
        f"{'.'.join(str(part) for part in item['loc'][1:]) or item['loc'][0]}: {item['msg']}"
        for item in error.errors()
    )
    return _error(422, "invalid", problems)


async def _guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
        return _error(403, "forbidden", f"Missing {CSRF_HEADER} header.")
    try:
        return await call_next(request)
    except Exception as error:
        # Not the exception's text: database errors quote the values of the failed statement.
        logger.error(
            "Unhandled %s on %s\n%s",
            type(error).__name__,
            request.method,
            "".join(traceback.format_tb(error.__traceback__)),
        )
        return _error(500, "internal", "Something went wrong.")


def create_app(settings: Settings | None = None, database: Database | None = None) -> FastAPI:
    """A database passed in belongs to the caller. Otherwise one is made at startup."""
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if database is not None:
            yield
            return
        url = settings.database_url
        if url is None or not url.get_secret_value():
            raise RuntimeError("DATABASE_URL is not set. The API cannot start without it.")
        app.state.database = Database(url.get_secret_value())
        try:
            yield
        finally:
            await app.state.database.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.database = database
    app.state.login_throttle = auth.LoginThrottle()
    app.state.password_throttle = auth.LoginThrottle(
        message="Too many wrong passwords. Try again later."
    )
    app.state.enquiry_limits = enquiries.EnquiryLimits()
    # What routes call "now". Tests replace it.
    app.state.clock = lambda: datetime.now(UTC)
    app.middleware("http")(_guard)
    app.add_exception_handler(DomainError, _domain_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    for router in ROUTERS:
        app.include_router(router)
    return app


app = create_app()
