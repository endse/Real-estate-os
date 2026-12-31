"""Records the caller's lines into audio/, one TTS request for all the lines of a voice.

From services/backend: uv run python ../../evals/bench/make_audio.py
Only lines without a clip are asked for. Raw answers are kept in .cache/ and tried again first.
--verify spends one judge request to transcribe the clips and compare them with their lines.
"""

import asyncio
import difflib
import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import config
import numpy as np
from audio import FRAME_BYTES, FRAME_S, Clips, align, split, to_line, wav_bytes
from beats import Interrupt, Murmur, Pause, Say
from gemini import DailyLimit, Gemini, GeminiError, audio_part
from judge import Judge
from scenarios import SCENARIOS

PROMPT = "Read each line separately with a two second silence between them:\n\n"
BETWEEN_REQUESTS_S = 25.0  # the free tier allows only a few a minute
USAGE = config.CACHE / "tts-usage.json"


def lines() -> list[dict]:
    """Every line a caller says, with the clip it belongs in."""
    found = []
    for scenario in SCENARIOS:
        for number, beat in enumerate(scenario.beats, start=1):
            if isinstance(beat, Pause):
                texts = [("a", beat.part1), ("b", beat.part2)]
            elif isinstance(beat, Say | Interrupt | Murmur):
                texts = [("", beat.text)]
            else:
                continue
            for part, text in texts:
                file = f"{scenario.name}/{number:02d}{part}.wav"
                found.append({"file": file, "voice": scenario.voice, "text": text})
    return found


def plausible(texts: list[str], pieces: list[bytes]) -> bool:
    """As many pieces as lines, and none far too long or short for its words."""
    if len(pieces) != len(texts):
        return False
    pace = [
        len(piece) / FRAME_BYTES * FRAME_S / len(text)
        for text, piece in zip(texts, pieces, strict=True)
        if len(text) >= 12
    ]
    if not pace:
        return True
    usual = float(np.median(pace))
    return all(usual / 2.5 <= p <= usual * 2.5 for p in pace)


class Speaker:
    """Asks the first model that still has requests left today."""

    def __init__(self, gemini: Gemini) -> None:
        self.gemini = gemini
        # The vendor's day ends at midnight Pacific time.
        self.day = f"{datetime.now(timezone(timedelta(hours=-8))):%Y-%m-%d}"
        stored = json.loads(USAGE.read_text()) if USAGE.exists() else {}
        self.used: dict[str, int] = stored.get(self.day, {})

    def _save(self) -> None:
        USAGE.parent.mkdir(parents=True, exist_ok=True)
        USAGE.write_text(json.dumps({self.day: self.used}))

    async def answers(self, voice: str, text: str):
        """Recordings of `text`: the ones already made first, then one new one per model."""
        raw = config.CACHE / "tts-raw"
        paths = {}
        for model in config.TTS_MODELS:
            key = hashlib.sha256(f"{model}\0{voice}\0{text}".encode()).hexdigest()[:24]
            paths[model] = raw / f"{key}.wav"
        for model, path in paths.items():
            if path.exists():
                yield path.read_bytes(), model
        for model, allowed in config.TTS_MODELS.items():
            if paths[model].exists() or self.used.get(model, 0) >= allowed:
                continue
            if sum(self.gemini.used.values()):
                await asyncio.sleep(BETWEEN_REQUESTS_S)
            before = self.gemini.used[model]
            try:
                wav = await self.gemini.speech(model, voice, text)
            except DailyLimit as error:
                print(error)
                self.used[model] = allowed
                continue
            except GeminiError as error:
                print(error)
                continue
            finally:
                self.used[model] = self.used.get(model, 0) + self.gemini.used[model] - before
                self._save()
            raw.mkdir(parents=True, exist_ok=True)
            paths[model].write_bytes(wav)
            yield wav, model


def cut(pcm: bytes, texts: list[str]) -> list[bytes]:
    """One piece per line, or nothing: at the long pauses, else by matching pauses to lengths."""
    for pieces in (split(pcm), align(pcm, texts)):
        if plausible(texts, pieces):
            return pieces
    return []


async def record(speaker: Speaker, voice: str, wanted: list[dict], halvings: int = 1) -> list[dict]:
    """One request for `wanted`; if no answer cuts cleanly, two smaller ones."""
    texts = [w["text"] for w in wanted]
    async for wav, model in speaker.answers(voice, PROMPT + "\n\n".join(texts)):
        if pieces := cut(to_line(wav), texts):
            for line, piece in zip(wanted, pieces, strict=True):
                path = config.AUDIO / line["file"]
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(wav_bytes(np.frombuffer(piece, dtype="<i2")))
            return [{**line, "model": model} for line in wanted]
        print(f"{voice}: an answer from {model} did not cut into {len(texts)} lines")
    if not halvings or len(wanted) < 2:
        return []
    half = len(wanted) // 2
    first = await record(speaker, voice, wanted[:half], halvings - 1)
    return first + await record(speaker, voice, wanted[half:], halvings - 1)


def save_manifest(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(entries, key=lambda e: e["file"])
    path.write_text(json.dumps(ordered, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


async def main() -> None:
    gemini = Gemini(config.load_secrets()["GEMINI_API_KEY"])
    manifest = config.AUDIO / "manifest.json"
    old = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    recorded, everything = Clips(config.AUDIO), lines()
    by_file = {e["file"]: e for e in old}
    keep = [
        by_file[line["file"]]
        for line in everything
        if line["file"] in by_file
        and (by_file[line["file"]]["voice"], by_file[line["file"]]["text"])
        == (line["voice"], line["text"])
        and recorded.has(line["text"], line["voice"])
    ]
    have = {(e["voice"], e["text"]) for e in keep}
    speaker = Speaker(gemini)
    try:
        for voice in dict.fromkeys(line["voice"] for line in everything):
            # A line two scenarios share is asked for once and written twice.
            wanted: dict[str, dict] = {}
            for line in everything:
                if line["voice"] == voice and (voice, line["text"]) not in have:
                    wanted.setdefault(line["text"], line)
            if wanted:
                keep += await record(speaker, voice, list(wanted.values()))
                save_manifest(manifest, _complete(everything, keep))
    finally:
        await gemini.close()
        save_manifest(manifest, _complete(everything, keep))
    made = _complete(everything, keep)
    print(f"{len(made)} of {len(everything)} lines recorded")
    print("TTS requests today:", speaker.used or "none")
    if "--verify" in sys.argv:
        gemini = Gemini(config.load_secrets()["GEMINI_API_KEY"])
        try:
            await verify(Judge(gemini, config.JUDGE_MODEL, config.CACHE / "judge"), made)
        except GeminiError as error:
            print(f"not checked: {config.redact(str(error))}")
        finally:
            await gemini.close()
            print(f"judge requests used: {dict(gemini.used)}")


HEARD = """Write down exactly what is said in each numbered clip, in the script it would normally
be written in. Return JSON {"clips": {"<number>": "<words>"}}."""


def likeness(a: str, b: str) -> float:
    """How alike two lines are, ignoring punctuation and spaces."""
    plain = [
        "".join(c for c in t.lower() if c.isalnum() or "\u0900" <= c <= "\u097f") for t in (a, b)
    ]
    return difflib.SequenceMatcher(None, *plain).ratio()


async def verify(judge: Judge, entries: list[dict]) -> None:
    """One request: does every clip hold its own line and not its neighbour's?"""
    unique = list({(e["voice"], e["text"]): e for e in entries}.values())
    parts: list[dict] = [{"text": HEARD}]
    for number, entry in enumerate(unique):
        parts += [
            {"text": f"Clip {number}:"},
            audio_part((config.AUDIO / entry["file"]).read_bytes()),
        ]
    heard = (await judge.ask(parts)).get("clips") or {}
    scores = [likeness(e["text"], str(heard.get(str(n), ""))) for n, e in enumerate(unique)]
    for number, (entry, score) in enumerate(zip(unique, scores, strict=True)):
        if score < 0.6:
            print(
                f"check {entry['file']} ({score:.2f}): wanted {entry['text']!r},"
                f" heard {heard.get(str(number))!r}"
            )
    print(f"{sum(s >= 0.6 for s in scores)} of {len(unique)} clips match their line")


def _complete(everything: list[dict], recorded: list[dict]) -> list[dict]:
    """An entry and a file for every line whose words have been recorded by its voice."""
    source = {(e["voice"], e["text"]): e for e in recorded}
    entries = []
    for line in everything:
        if found := source.get((line["voice"], line["text"])):
            path = config.AUDIO / line["file"]
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((config.AUDIO / found["file"]).read_bytes())
            entries.append({**line, "model": found["model"]})
    return entries


if __name__ == "__main__":
    config.utf8()
    asyncio.run(main())
