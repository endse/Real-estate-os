"""Exotel AgentStream wire format. Every value we send is a string."""

import base64
import binascii
import json
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Connected:
    pass


@dataclass(frozen=True)
class Start:
    stream_sid: str
    call_sid: str
    account_sid: str
    sample_rate: int
    from_number: str | None = None
    to_number: str | None = None
    custom_parameters: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Media:
    pcm: bytes
    timestamp_ms: int | None = None


@dataclass(frozen=True)
class Dtmf:
    digit: str


@dataclass(frozen=True)
class Mark:
    name: str


@dataclass(frozen=True)
class Stop:
    reason: str = ""


Inbound = Connected | Start | Media | Dtmf | Mark | Stop


def mask_number(number: str | None) -> str | None:
    """Hide all but the last four digits. Short values are hidden completely."""
    if not number:
        return None
    digits = "".join(c for c in number if c.isdigit())
    return "******" + digits[-4:] if len(digits) > 4 else "******"


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("expected a non-empty string")
    return value


def _parse(data: dict) -> Inbound | None:
    event = data.get("event")
    if event == "connected":
        return Connected()
    if event == "start":
        start = data["start"]
        caller, called = start.get("from"), start.get("to")
        params = start.get("custom_parameters") or {}
        return Start(
            stream_sid=_text(start.get("stream_sid") or data.get("stream_sid")),
            call_sid=_text(start["call_sid"]),
            account_sid=str(start.get("account_sid", "")),
            sample_rate=int(start["media_format"]["sample_rate"]),
            from_number=caller if isinstance(caller, str) else None,
            to_number=called if isinstance(called, str) else None,
            custom_parameters={str(k): str(v) for k, v in dict(params).items()},
        )
    if event == "media":
        media = data["media"]
        pcm = base64.b64decode(_text(media["payload"]), validate=True)
        timestamp = media.get("timestamp")
        return Media(pcm, None if timestamp is None else int(timestamp))
    if event == "dtmf":
        return Dtmf(_text(data["dtmf"]["digit"]))
    if event == "mark":
        return Mark(_text(data["mark"]["name"]))
    if event == "stop":
        return Stop(str((data.get("stop") or {}).get("reason", "")))
    return None


def parse_message(raw: str | bytes) -> Inbound | None:
    """Return None for anything malformed or unknown."""
    try:
        data = json.loads(raw)
        return _parse(data) if isinstance(data, dict) else None
    except (ValueError, KeyError, TypeError, AttributeError, binascii.Error, RecursionError):
        return None


def media_message(stream_sid: str, pcm: bytes) -> dict:
    payload = base64.b64encode(pcm).decode("ascii")
    return {"event": "media", "stream_sid": str(stream_sid), "media": {"payload": payload}}


def mark_message(stream_sid: str, name: str) -> dict:
    return {"event": "mark", "stream_sid": str(stream_sid), "mark": {"name": str(name)}}


def clear_message(stream_sid: str) -> dict:
    return {"event": "clear", "stream_sid": str(stream_sid)}


def stop_message(stream_sid: str) -> dict:
    return {"event": "stop", "stream_sid": str(stream_sid)}
