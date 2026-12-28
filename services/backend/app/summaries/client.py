"""Asks a model for a call summary. Another vendor needs only another Summarizer.

Failures carry a short code and nothing else: no transcript, key or vendor message.
"""

import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from app.domain.calls import Turn

URL = "https://api.openai.com/v1/responses"
TIMEOUT_S = 45.0
PROMPT_FILE = Path(__file__).parent / "prompts" / "summary_v2.md"
_TRIES = 2  # for output that cannot be used
_DEVANAGARI = re.compile(r"[\u0900-\u097f]")


class SummaryError(Exception):
    def __init__(self, code: str, *, retryable: bool) -> None:
        super().__init__(code)
        self.code = code
        self.retryable = retryable


class Claim(BaseModel):
    """What the model says the caller wants. Not yet checked."""

    value: Any
    turn: int
    quote: str


class Objection(BaseModel):
    text: str
    turn: int
    quote: str


class ModelSummary(BaseModel):
    summary: str
    interest: Literal["hot", "warm", "cold", "unknown"]
    requirements: dict[str, Claim | None]
    objections: list[Objection]
    next_step: str | None


class Summarizer(Protocol):
    model: str

    async def summarize(self, turns: Sequence[Turn], recorded: Sequence[str] = ()) -> ModelSummary:
        """recorded: what the CRM itself saved from the call. Raises SummaryError."""
        ...


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


_STRING = {"type": "string"}
_INTEGER = {"type": "integer"}
_VALUES: dict[str, dict[str, Any]] = {
    "city": _STRING,
    "locality": _STRING,
    "property_type": {"type": "string", "enum": ["apartment", "builder_floor", "villa", "plot"]},
    "bhk": _INTEGER,
    "budget_min_inr": _INTEGER,
    "budget_max_inr": _INTEGER,
    "purpose": {"type": "string", "enum": ["live_in", "investment"]},
    "timeline": _STRING,
}
_EVIDENCE = {"turn": _INTEGER, "quote": _STRING}
SCHEMA = _object(
    {
        "summary": _STRING,
        "interest": {"type": "string", "enum": ["hot", "warm", "cold", "unknown"]},
        "requirements": _object(
            {
                name: _nullable(_object({"value": value, **_EVIDENCE}))
                for name, value in _VALUES.items()
            }
        ),
        "objections": {"type": "array", "items": _object({"text": _STRING, **_EVIDENCE})},
        "next_step": _nullable(_STRING),
    }
)


class _Unreadable(Exception):
    pass


def _english_parts(result: ModelSummary) -> str:
    """Everything but the quotes. The CRM searches and sorts these, so one script only."""
    values = [str(claim.value) for claim in result.requirements.values() if claim]
    notes = [item.text for item in result.objections]
    return " ".join([result.summary, result.next_step or "", *values, *notes])


def _parse(response: httpx.Response) -> ModelSummary:
    try:
        body = response.json()
        if body["status"] == "failed":
            raise SummaryError("server_error", retryable=True)
        parts = [
            part for item in body["output"] if item["type"] == "message" for part in item["content"]
        ]
        if any(part["type"] == "refusal" for part in parts):
            raise SummaryError("refused", retryable=False)
        if body["status"] != "completed":
            raise _Unreadable
        written = "".join(part["text"] for part in parts if part["type"] == "output_text")
        result = ModelSummary.model_validate(json.loads(written))
        if _DEVANAGARI.search(_english_parts(result)):
            raise _Unreadable
        return result
    except (ValueError, KeyError, TypeError, AttributeError, ValidationError):
        raise _Unreadable from None


class OpenAISummarizer:
    def __init__(self, http: httpx.AsyncClient, api_key: str, model: str) -> None:
        self._http = http
        self._key = api_key
        self.model = model
        self._instructions = PROMPT_FILE.read_text(encoding="utf-8")

    async def summarize(self, turns: Sequence[Turn], recorded: Sequence[str] = ()) -> ModelSummary:
        # JSON, so that nothing a caller says can pass itself off as another turn or a record.
        given = json.dumps(
            {
                "recorded": list(recorded),
                "transcript": [
                    {"turn": n, "speaker": t.speaker, "text": t.text} for n, t in enumerate(turns)
                ],
            },
            ensure_ascii=False,
        )
        body = {
            "model": self.model,
            "instructions": self._instructions,
            "input": given,
            "store": False,
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "call_summary",
                    "schema": SCHEMA,
                    "strict": True,
                }
            },
        }
        for _ in range(_TRIES):
            try:
                return _parse(await self._post(body))
            except _Unreadable:
                continue
        raise SummaryError("invalid_output", retryable=False)

    async def _post(self, body: dict[str, Any]) -> httpx.Response:
        try:
            response = await self._http.post(
                URL,
                json=body,
                headers={"Authorization": f"Bearer {self._key}"},
                timeout=TIMEOUT_S,
            )
        except httpx.TimeoutException:
            raise SummaryError("timeout", retryable=True) from None
        except httpx.HTTPError:
            raise SummaryError("network", retryable=True) from None
        status = response.status_code
        if status == 429:
            raise SummaryError("rate_limited", retryable=True)
        if status >= 500:
            raise SummaryError("server_error", retryable=True)
        if status != 200:
            raise SummaryError(f"http_{status}", retryable=False)
        return response
