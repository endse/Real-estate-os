"""The Gemini REST calls the benchmark makes (speech and the judge), careful with a free key."""

import asyncio
import base64
import json
import re
from collections import Counter

import httpx

URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TRIES = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


class GeminiError(RuntimeError):
    """Carries the model, status and quota only: never the key or the request."""


class DailyLimit(GeminiError):
    """No more requests to this model today."""


def quota(body: object) -> tuple[str, float]:
    """(which quota ran out and its size, seconds the vendor says to wait) from a 429 body."""
    error = body.get("error", {}) if isinstance(body, dict) else {}
    names, wait = [], 0.0
    for detail in error.get("details", []):
        for violation in detail.get("violations", []):
            names.append(f"{violation.get('quotaId')}={violation.get('quotaValue', '0')}")
        if delay := re.fullmatch(r"([\d.]+)s", str(detail.get("retryDelay", ""))):
            wait = float(delay.group(1))
    return ", ".join(names), wait


class Gemini:
    def __init__(self, api_key: str, timeout_s: float = 300.0) -> None:
        self._client = httpx.AsyncClient(
            headers={"x-goog-api-key": api_key}, timeout=httpx.Timeout(timeout_s)
        )
        self.used: Counter[str] = Counter()  # requests made, per model
        self._spent: dict[str, str] = {}

    async def close(self) -> None:
        await self._client.aclose()

    async def parts(self, model: str, parts: list[dict], config: dict) -> list[dict]:
        """The answer's parts. Waits when the vendor says to, and gives up on a daily limit."""
        if model in self._spent:
            raise DailyLimit(self._spent[model])
        body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": config}
        problem = "no answer"
        for attempt in range(TRIES):
            wait = 10.0 * 2**attempt
            self.used[model] += 1
            try:
                response = await self._client.post(URL.format(model=model), json=body)
                if response.status_code == 200:
                    return response.json()["candidates"][0]["content"]["parts"]
                problem = f"HTTP {response.status_code}"
                if response.status_code == 429:
                    name, asked = quota(response.json())
                    problem += f" {name}"
                    if "PerDay" in name:
                        self._spent[model] = f"{model}: {problem}"
                        raise DailyLimit(self._spent[model])
                    wait = max(asked + 2.0, 20.0)
                elif response.status_code not in RETRY_STATUS:
                    break
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as error:
                problem = type(error).__name__
            if attempt < TRIES - 1:
                await asyncio.sleep(min(wait, 90.0))
        raise GeminiError(f"{model}: {problem}")

    async def json(self, model: str, parts: list[dict]) -> dict:
        config = {"temperature": 0, "responseMimeType": "application/json"}
        answer = await self.parts(model, parts, config)
        try:
            value = json.loads("".join(p.get("text", "") for p in answer))
        except ValueError:
            raise GeminiError(f"{model}: answer was not JSON") from None
        if not isinstance(value, dict):
            raise GeminiError(f"{model}: answer was not a JSON object")
        return value

    async def speech(self, model: str, voice: str, text: str) -> bytes:
        """A WAV file of the text being spoken."""
        config = {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        }
        for part in await self.parts(model, [{"text": text}], config):
            if data := (part.get("inlineData") or {}).get("data"):
                wav = base64.b64decode(data)
                if wav[:4] == b"RIFF":
                    return wav
                return _with_header(wav)
        raise GeminiError(f"{model}: no audio")


def _with_header(pcm: bytes) -> bytes:
    """Some speech models send bare 24 kHz PCM16."""
    import io
    import wave

    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(pcm)
    return out.getvalue()


def audio_part(wav: bytes) -> dict:
    return {"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav).decode()}}
