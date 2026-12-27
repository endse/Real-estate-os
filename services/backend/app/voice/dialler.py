"""Places callback calls and asks what became of them.

Nothing here is logged or raised that holds the token, the stream URL, credentials or a number.
"""

import logging
import re
import secrets
from dataclasses import dataclass
from typing import Literal, Protocol
from urllib.parse import quote, urlsplit

import httpx

from app.settings import Settings

logger = logging.getLogger(__name__)

TIMEOUT_S = 10.0
MAX_URL = 600
_CALL_ID = re.compile(r"[A-Za-z0-9_\-]{1,100}")
_HOST = re.compile(r"[A-Za-z0-9.\-]+")
_STATUSES = {
    "busy": "busy",
    "no-answer": "no_answer",
    "failed": "failed",
    "canceled": "failed",
    "completed": "completed",
}
REQUIRED = (
    "EXOTEL_ACCOUNT_SID",
    "EXOTEL_API_KEY",
    "EXOTEL_API_TOKEN",
    "EXOTEL_API_HOST",
    "EXOTEL_STREAM_URL",
    "EXOTEL_WS_USER",
    "EXOTEL_WS_PASSWORD",
)


@dataclass(frozen=True)
class DialResult:
    outcome: Literal["placed", "refused", "unknown"]
    provider_call_id: str | None = None


class Dialler(Protocol):
    async def place(self, number: str, caller_id: str, token: str) -> DialResult: ...

    async def status(self, provider_call_id: str) -> str | None:
        """busy, no_answer, failed or completed; None if not over or not known."""
        ...


class DevDialler:
    """No phone network: the attempt rings until the dev phone page answers it."""

    async def place(self, number: str, caller_id: str, token: str) -> DialResult:
        return DialResult("placed", f"dev-{secrets.token_hex(16)}")

    async def status(self, provider_call_id: str) -> str | None:
        return None


def _value(settings: Settings, name: str) -> str:
    value = getattr(settings, name.lower())
    if value is None:
        return ""
    return value if isinstance(value, str) else value.get_secret_value()


def config_problem(settings: Settings) -> str | None:
    """Why real calls cannot be made, naming the setting. Never its value."""
    for name in REQUIRED:
        if not _value(settings, name).strip():
            return f"{name} is not set."
    if not _HOST.fullmatch(settings.exotel_api_host):
        return "EXOTEL_API_HOST must be a host name only."
    url = urlsplit(settings.exotel_stream_url)
    if url.scheme != "wss" or not url.hostname or "@" in url.netloc or url.query or url.fragment:
        return "EXOTEL_STREAM_URL must be a wss:// address without credentials or a query."
    if len(_stream_url(settings, "x" * 43)) > MAX_URL:
        return f"EXOTEL_STREAM_URL with the credentials is over {MAX_URL} characters."
    return None


def _stream_url(settings: Settings, token: str) -> str:
    url = urlsplit(settings.exotel_stream_url)
    user = quote(_value(settings, "EXOTEL_WS_USER"), safe="")
    password = quote(_value(settings, "EXOTEL_WS_PASSWORD"), safe="")
    return f"wss://{user}:{password}@{url.netloc}{url.path}?cb={token}"


class ExotelDialler:
    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings
        sid = quote(_value(settings, "EXOTEL_ACCOUNT_SID"), safe="")
        self._base = f"https://{settings.exotel_api_host}/v1/Accounts/{sid}/Calls"
        self._auth = (
            _value(settings, "EXOTEL_API_KEY"),
            _value(settings, "EXOTEL_API_TOKEN"),
        )

    async def place(self, number: str, caller_id: str, token: str) -> DialResult:
        """Only a clear 4xx is a refusal. Anything else unclear may have rung the phone."""
        form = {
            "From": number,
            "CallerId": caller_id,
            "StreamUrl": _stream_url(self._settings, token),
            "StreamType": "bidirectional",
            "TimeLimit": str(self._settings.max_call_seconds),
        }
        try:
            response = await self._http.post(
                f"{self._base}/connect.json", data=form, auth=self._auth, timeout=TIMEOUT_S
            )
        except Exception as error:
            logger.warning("dial: %s", type(error).__name__)
            return DialResult("unknown")
        if 400 <= response.status_code < 500 and response.status_code != 408:
            logger.warning("dial refused with status %d", response.status_code)
            return DialResult("refused")
        call = _call(response)
        sid = call.get("Sid")
        if isinstance(sid, str) and _CALL_ID.fullmatch(sid):
            return DialResult("placed", sid)
        logger.warning("dial: unclear answer, status %d", response.status_code)
        return DialResult("unknown")

    async def status(self, provider_call_id: str) -> str | None:
        if not _CALL_ID.fullmatch(provider_call_id):
            return None
        try:
            response = await self._http.get(
                f"{self._base}/{provider_call_id}.json", auth=self._auth, timeout=TIMEOUT_S
            )
        except Exception as error:
            logger.warning("call status: %s", type(error).__name__)
            return None
        status = _call(response).get("Status")
        return _STATUSES.get(status) if isinstance(status, str) else None


def _call(response: httpx.Response) -> dict:
    """The Call object of a successful answer, or nothing."""
    if not response.is_success:
        return {}
    try:
        call = response.json()["Call"]
    except (ValueError, KeyError, TypeError):
        return {}
    return call if isinstance(call, dict) else {}
