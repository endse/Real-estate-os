"""PCM16 mono 8 kHz in 20 ms frames: loudness, WAV files, line noise and recorded lines."""

import io
import json
import wave
from pathlib import Path

import numpy as np
import soxr

RATE = 8000
FRAME_S = 0.02
FRAME_BYTES = 320
LOUD_RMS = 300.0
TRIM_RMS = 200.0
NOISE_RMS = 20.0


def rms(pcm: bytes) -> float:
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    return float(np.sqrt(np.mean(samples**2))) if samples.size else 0.0


def is_loud(frame: bytes) -> bool:
    return rms(frame) > LOUD_RMS


def frames(pcm: bytes) -> list[bytes]:
    """Whole 20 ms frames, the last one padded with silence."""
    return [
        pcm[i : i + FRAME_BYTES].ljust(FRAME_BYTES, b"\0") for i in range(0, len(pcm), FRAME_BYTES)
    ]


def trim(pcm: bytes) -> bytes:
    """Cut leading and trailing silence, on frame boundaries."""
    parts = frames(pcm)
    loud = [i for i, frame in enumerate(parts) if rms(frame) > TRIM_RMS]
    return b"".join(parts[loud[0] : loud[-1] + 1]) if loud else b""


def read_wav(source: Path | bytes) -> tuple[np.ndarray, int]:
    handle = io.BytesIO(source) if isinstance(source, bytes) else str(source)
    with wave.open(handle, "rb") as wav:
        if wav.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        data = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
        channels, rate = wav.getnchannels(), wav.getframerate()
    return (data.reshape(-1, channels) if channels > 1 else data), rate


def wav_bytes(samples: np.ndarray, rate: int = RATE) -> bytes:
    """`samples` is mono, or frames by channels."""
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1 if samples.ndim == 1 else samples.shape[1])
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.astype("<i2").tobytes())
    return out.getvalue()


def to_line(wav: bytes) -> bytes:
    """A vendor's WAV as trimmed telephone audio."""
    samples, rate = read_wav(wav)
    if samples.ndim > 1:
        samples = samples[:, 0]
    if rate != RATE:
        samples = soxr.resample(samples, rate, RATE)
    return trim(np.asarray(samples, dtype="<i2").tobytes())


def noise_frame(rng: np.random.Generator) -> bytes:
    return rng.normal(0.0, NOISE_RMS, FRAME_BYTES // 2).astype("<i2").tobytes()


def split(pcm: bytes, silence_s: float = 0.9) -> list[bytes]:
    """Cut a recording of several lines at every silence longer than `silence_s`."""
    pieces: list[list[bytes]] = [[]]
    quiet = 0
    for frame in frames(pcm):
        quiet = 0 if rms(frame) > TRIM_RMS else quiet + 1
        if quiet * FRAME_S > silence_s and any(rms(f) > TRIM_RMS for f in pieces[-1]):
            pieces.append([])
        pieces[-1].append(frame)
    trimmed = (trim(b"".join(piece)) for piece in pieces)
    return [p for p in trimmed if len(p) >= 5 * FRAME_BYTES]  # a click is not a line


def align(pcm: bytes, texts: list[str], silence_s: float = 0.3) -> list[bytes]:
    """Cut at the silences that best give each line a length in proportion to its words.

    For a voice that pauses no longer between lines than within one. Empty if it cannot be done.
    """
    loud = [rms(frame) > TRIM_RMS for frame in frames(pcm)]
    if not any(loud) or not texts:
        return []
    # (end of the speech before, start of the speech after) for every silence long enough.
    cuts, last = [], loud.index(True)
    for index in range(last + 1, len(loud)):
        if loud[index]:
            if (index - last - 1) * FRAME_S >= silence_s:
                cuts.append((last + 1, index))
            last = index
    edges = [(loud.index(True), loud.index(True)), *cuts, (last + 1, last + 1)]
    words = [len(text) + 4 for text in texts]  # short lines take longer per letter
    spoken = (last + 1 - edges[0][1]) - sum(
        sorted((b - a for a, b in cuts), reverse=True)[: len(texts) - 1]
    )
    pace = spoken / sum(words)
    # best[j]: (cost, edges used) of the first lines ending at edge j.
    best = {0: (0.0, [0])}
    for number, size in enumerate(words):
        following: dict[int, tuple[float, list[int]]] = {}
        ends = [len(edges) - 1] if number == len(words) - 1 else range(1, len(edges) - 1)
        for end in ends:
            for start, (cost, path) in best.items():
                length = edges[end][0] - edges[start][1]
                if start >= end or length <= 0:
                    continue
                gap_s = (edges[end][1] - edges[end][0]) * FRAME_S
                total = cost + (np.log(length / (pace * size)) / 0.25) ** 2 - 4.0 * gap_s
                if end not in following or total < following[end][0]:
                    following[end] = (total, [*path, end])
        best = following
    if len(edges) - 1 not in best:
        return []
    path = best[len(edges) - 1][1]
    return [
        trim(pcm[edges[a][1] * FRAME_BYTES : edges[b][0] * FRAME_BYTES])
        for a, b in zip(path, path[1:], strict=False)
    ]


class Clips:
    """The recorded lines, so that every arm hears identical audio and no run needs TTS."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        manifest = folder / "manifest.json"
        entries = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
        self.files = {(e["voice"], e["text"]): e["file"] for e in entries}

    def has(self, text: str, voice: str) -> bool:
        name = self.files.get((voice, text))
        return bool(name) and (self._folder / name).exists()

    def say(self, text: str, voice: str) -> bytes:
        if not self.has(text, voice):
            raise LookupError(f"no recording of a line by {voice}; run make_audio.py")
        samples, rate = read_wav(self._folder / self.files[voice, text])
        if rate != RATE or samples.ndim != 1:
            raise ValueError("recorded lines must be 8 kHz mono PCM16")
        return samples.tobytes()
