"""Smart Turn v3.2: does the caller's last utterance sound finished, or only paused?

It listens to the sound of the voice, not the words, so it needs no transcript. The model is
`models/smart-turn-v3.2-cpu.onnx` (Pipecat, BSD 2-Clause, see models/README.md). It expects the last
8 s of 16 kHz audio as Whisper log-mel features, computed here with numpy.
"""

import logging
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import numpy as np
import soxr

from app.settings import Settings
from app.voice.providers.base import SAMPLE_RATE

logger = logging.getLogger(__name__)

MODEL_PATH = Path(__file__).parent / "models" / "smart-turn-v3.2-cpu.onnx"
WINDOW_S = 8
_RATE = 16000
_N_FFT, _HOP, _MELS = 400, 160, 80
_SAMPLES = WINDOW_S * _RATE


def _mel_filters() -> np.ndarray:
    """Slaney-style mel filter bank, as Whisper uses."""
    linear_hz, log_start_hz, log_step = 200 / 3, 1000.0, np.log(6.4) / 27

    def to_mel(hz: np.ndarray) -> np.ndarray:
        log_part = log_start_hz / linear_hz + np.log(np.maximum(hz, 1e-9) / log_start_hz) / log_step
        return np.where(hz >= log_start_hz, log_part, hz / linear_hz)

    def to_hz(mel: np.ndarray) -> np.ndarray:
        start = log_start_hz / linear_hz
        return np.where(
            mel >= start, log_start_hz * np.exp(log_step * (mel - start)), linear_hz * mel
        )

    bins = np.linspace(0, _RATE / 2, _N_FFT // 2 + 1)
    edges = to_hz(np.linspace(0, float(to_mel(np.array(_RATE / 2))), _MELS + 2))
    rising = (bins - edges[:-2, None]) / np.diff(edges)[:-1, None]
    falling = (edges[2:, None] - bins) / np.diff(edges)[1:, None]
    return np.maximum(0, np.minimum(rising, falling)) * (2 / (edges[2:] - edges[:-2]))[:, None]


_FILTERS = _mel_filters()
_WINDOW = np.hanning(_N_FFT + 1)[:-1]


def log_mel(audio: np.ndarray) -> np.ndarray:
    """Whisper features for exactly 8 s of 16 kHz float audio: shape (80, 800)."""
    audio = (audio - audio.mean()) / np.sqrt(audio.var() + 1e-7)
    padded = np.pad(audio, _N_FFT // 2, mode="reflect")
    windows = np.lib.stride_tricks.sliding_window_view(padded, _N_FFT)[::_HOP][:-1]
    power = np.abs(np.fft.rfft(windows * _WINDOW, axis=1)) ** 2
    logs = np.log10(np.maximum(_FILTERS @ power.T, 1e-10))
    return ((np.maximum(logs, logs.max() - 8.0) + 4.0) / 4.0).astype(np.float32)


class TurnDetector:
    """Thread-safe once built. One is shared by every call."""

    def __init__(self, path: Path = MODEL_PATH) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1  # many calls share the CPU
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(path), sess_options=options, providers=["CPUExecutionProvider"]
        )

    def finished(self, pcm: bytes) -> float:
        """Probability (0 to 1) that the speech in this 8 kHz PCM16 audio is a complete turn."""
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        audio = soxr.resample(samples, SAMPLE_RATE, _RATE)[-_SAMPLES:]
        audio = np.pad(audio, (_SAMPLES - len(audio), 0))
        output = self._session.run(None, {"input_features": log_mel(audio)[None]})
        return float(np.ravel(output[0])[0])


@lru_cache(maxsize=1)
def _shared() -> TurnDetector | None:
    try:
        detector = TurnDetector()
        detector.finished(bytes(SAMPLE_RATE * 2))  # the first run is the slow one
        return detector
    except Exception as exc:
        logger.error("turn detector unavailable (%s); using the vendor's own", type(exc).__name__)
        return None


def turn_scorer(settings: Settings) -> Callable[[bytes], float] | None:
    """None if switched off or not loadable: then the vendor alone decides when a turn is over."""
    detector = _shared() if settings.turn_detector == "smart_turn" else None
    return detector.finished if detector else None
