"""PCM16 LE <-> G.711 mu-law, and streaming sample-rate conversion."""

import numpy as np
import soxr

_BIAS = 0x84
_CLIP = 32635


def _encode_table() -> np.ndarray:
    """mu-law byte for every int16 value, indexed by its bit pattern read as uint16."""
    samples = np.arange(65536, dtype=np.uint16).view(np.int16).astype(np.int32)
    sign = np.where(samples < 0, 0x80, 0)
    magnitude = np.minimum(np.abs(samples), _CLIP) + _BIAS
    exponent = np.floor(np.log2(magnitude)).astype(np.int32) - 7
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    return (~(sign | (exponent << 4) | mantissa) & 0xFF).astype(np.uint8)


def _decode_table() -> np.ndarray:
    codes = ~np.arange(256, dtype=np.int32) & 0xFF
    magnitude = ((((codes & 0x0F) << 3) + _BIAS) << ((codes >> 4) & 0x07)) - _BIAS
    return np.where(codes & 0x80, -magnitude, magnitude).astype("<i2")


_ENCODE = _encode_table()
_DECODE = _decode_table()


def pcm16_to_mulaw(pcm: bytes) -> bytes:
    """Encode PCM16 LE. The input must hold whole samples."""
    return _ENCODE[np.frombuffer(pcm, dtype="<u2")].tobytes()


def mulaw_to_pcm16(data: bytes) -> bytes:
    """Decode mu-law to PCM16 LE."""
    return _DECODE[np.frombuffer(data, dtype=np.uint8)].tobytes()


def _to_int16(samples: np.ndarray) -> np.ndarray:
    return np.clip(np.rint(samples), -32768, 32767).astype(np.int16)


class _LowPass:
    """Short streaming FIR (windowed sinc). Delays the signal by about 2 ms."""

    def __init__(self, rate: int, cutoff: float) -> None:
        taps = rate * 4 // 1000 | 1
        n = np.arange(taps) - taps // 2
        kernel = np.sinc(2 * cutoff / rate * n) * np.hamming(taps)
        self._kernel = kernel / kernel.sum()
        self.reset()

    def reset(self) -> None:
        self._history = np.zeros(len(self._kernel) - 1)

    def process(self, samples: np.ndarray) -> np.ndarray:
        buffer = np.concatenate((self._history, samples))
        self._history = buffer[len(samples) :]
        return np.convolve(buffer, self._kernel, mode="valid")


class StreamResampler:
    """Stateful resampler for a stream of PCM16 LE mono chunks.

    soxr's filtered qualities hold back 40-110 ms in 20 ms streaming, too much for a phone
    call. So soxr runs in its zero-delay cubic mode ("QQ"), and the anti-alias / anti-image
    filtering that mode lacks is done by a short low-pass at the higher of the two rates.

    soxr works in float32 here: its int16 output adds random dither.
    """

    def __init__(self, in_rate: int, out_rate: int) -> None:
        self._stream = soxr.ResampleStream(in_rate, out_rate, 1, dtype="float32", quality="QQ")
        self._filter = _LowPass(max(in_rate, out_rate), 0.46 * min(in_rate, out_rate))
        self._downsampling = out_rate < in_rate
        self._carry = b""

    def process(self, pcm: bytes) -> bytes:
        data = self._carry + pcm
        usable = len(data) & ~1
        self._carry = data[usable:]
        if not usable:
            return b""
        samples = np.frombuffer(data[:usable], dtype="<i2").astype(np.float32)
        if self._downsampling:
            out = self._stream.resample_chunk(self._filter.process(samples).astype(np.float32))
        else:
            out = self._stream.resample_chunk(samples)
            if len(out):
                out = self._filter.process(out)
        return _to_int16(out).astype("<i2").tobytes()

    def reset(self) -> None:
        """Forget buffered audio, so none of it leaks into what comes next."""
        self._stream.clear()
        self._filter.reset()
        self._carry = b""
