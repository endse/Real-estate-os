"""Records the gateway's own clips in the agent's voice. Run again after changing the voice:

uv run python -m app.voice.make_sounds
"""

import base64
import shutil
import wave

import httpx
import numpy as np
import soxr

from app.settings import get_settings
from app.voice.providers.base import FRAME_BYTES, SAMPLE_RATE
from app.voice.sounds import SOUNDS_DIR

MODEL = "gemini-3.1-flash-tts-preview"
URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
RATE = 24000
MIN_PAUSE_FRAMES = 20  # of 20 ms
WAIT_RMS, LISTEN_RMS = 2200, 600  # a listening sound is much quieter than speech
CLIPS = {
    ("wait", "hi"): [
        "एक सेकंड।", "बस देख रही हूँ।", "एक मिनट, देखती हूँ।", "रुकिए, देखकर बताती हूँ।",
        "बस एक सेकंड।", "अभी देखती हूँ।", "ज़रा देख लूँ।",
    ],
    ("wait", "en"): [
        "One second.", "Let me look.", "Just checking.", "One moment.", "Let me see.",
    ],
    ("listen", "hi"): ["हम्म।", "जी।", "हाँ।"],
    ("listen", "en"): ["Mm-hmm.", "Right.", "Okay."],
}  # fmt: skip


def speak(texts: list[str], voice: str, key: str) -> np.ndarray:
    """All in one request: the free plan allows only ten a day. 24 kHz.

    Only the lines are sent. An instruction such as "read each line" would be read out too.
    """
    body = {
        "contents": [{"parts": [{"text": "\n\n[long pause]\n\n".join(texts)}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    reply = httpx.post(URL, headers={"x-goog-api-key": key}, json=body, timeout=180)
    if reply.status_code != 200:
        raise RuntimeError(f"no speech (HTTP {reply.status_code})")
    part = reply.json()["candidates"][0]["content"]["parts"][0]["inlineData"]
    if part["mimeType"] != f"audio/l16; rate={RATE}; channels=1":
        raise RuntimeError(f"unexpected audio format {part['mimeType']}")
    return np.frombuffer(base64.b64decode(part["data"]), dtype="<i2").astype(np.float32)


def split(samples: np.ndarray, count: int) -> list[np.ndarray]:
    """Cut at the pauses, one piece for each line."""
    size = RATE // 50
    levels = np.array(
        [np.sqrt(np.mean(samples[i : i + size] ** 2)) for i in range(0, len(samples), size)]
    )
    loud = np.where(levels > 0.02 * levels.max())[0]
    cuts = np.where(np.diff(loud) > MIN_PAUSE_FRAMES)[0]
    if len(cuts) + 1 != count:
        raise RuntimeError(f"heard {len(cuts) + 1} clips for {count} lines; run it again")
    starts, ends = [loud[0], *loud[cuts + 1]], [*loud[cuts], loud[-1]]
    return [samples[s * size : (e + 1) * size] for s, e in zip(starts, ends, strict=True)]


def finish(samples: np.ndarray, rms: float) -> bytes:
    """Phone rate, no silence around it, a set loudness, whole frames."""
    out = soxr.resample(samples, RATE, SAMPLE_RATE)
    size = FRAME_BYTES // 2
    levels = [float(np.sqrt(np.mean(out[i : i + size] ** 2))) for i in range(0, len(out), size)]
    loud = [i for i, level in enumerate(levels) if level > 0.05 * max(levels)]
    out = out[loud[0] * size : (loud[-1] + 1) * size]
    out = out * (rms / np.sqrt(np.mean(out**2)))
    fade = min(80, len(out) // 4)
    out[:fade] *= np.linspace(0, 1, fade)
    out[-fade:] *= np.linspace(1, 0, fade)
    pcm = np.clip(out, -32768, 32767).astype("<i2").tobytes()
    return pcm + bytes(-len(pcm) % FRAME_BYTES)


def main() -> None:
    settings = get_settings()
    key = settings.gemini_api_key.get_secret_value()
    texts = [text for lines in CLIPS.values() for text in lines]
    pieces = iter(split(speak(texts, settings.gemini_live_voice, key), len(texts)))
    made = {}
    for (kind, language), lines in CLIPS.items():
        for number, text in enumerate(lines, start=1):
            pcm = finish(next(pieces), LISTEN_RMS if kind == "listen" else WAIT_RMS)
            made[f"{kind}/{language}/{number}.wav"] = pcm
            print(kind, language, number, text, f"{len(pcm) // 16} ms")
    shutil.rmtree(SOUNDS_DIR, ignore_errors=True)
    for name, pcm in made.items():
        path = SOUNDS_DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as clip:
            clip.setnchannels(1)
            clip.setsampwidth(2)
            clip.setframerate(SAMPLE_RATE)
            clip.writeframes(pcm)
    (SOUNDS_DIR / "voice.txt").write_text(settings.gemini_live_voice + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
