import numpy as np
import pytest

from app.voice.audio import StreamResampler, mulaw_to_pcm16, pcm16_to_mulaw


def pcm(*values: int) -> bytes:
    return np.array(values, dtype="<i2").tobytes()


def tone(freq: float, rate: int, seconds: float = 1.0) -> bytes:
    t = np.arange(int(rate * seconds)) / rate
    return (10000 * np.sin(2 * np.pi * freq * t)).astype("<i2").tobytes()


def stream(resampler: StreamResampler, data: bytes, chunk: int) -> np.ndarray:
    out = b"".join(resampler.process(data[i : i + chunk]) for i in range(0, len(data), chunk))
    return np.frombuffer(out, dtype="<i2")


def test_mulaw_known_values():
    assert pcm16_to_mulaw(pcm(0, 32767, -32768)) == b"\xff\x80\x00"
    decoded = np.frombuffer(mulaw_to_pcm16(b"\xff\x7f\x80\x00"), dtype="<i2")
    assert decoded.tolist() == [0, 0, 32124, -32124]


def test_mulaw_round_trip_stays_within_quantisation():
    original = np.arange(-32768, 32768, dtype=np.int32)
    encoded = pcm16_to_mulaw(original.astype("<i2").tobytes())
    decoded = np.frombuffer(mulaw_to_pcm16(encoded), dtype="<i2").astype(np.int32)
    error = np.abs(decoded - np.clip(original, -32635, 32635))
    # The step size doubles with each segment: at most half a step of error.
    assert np.all(error <= (np.abs(original) + 132) / 32 + 4)


@pytest.mark.parametrize("in_rate,out_rate", [(8000, 16000), (24000, 8000)])
def test_resampled_tone_keeps_duration_and_frequency(in_rate, out_rate):
    out = stream(StreamResampler(in_rate, out_rate), tone(440, in_rate), in_rate // 50 * 2)
    assert abs(len(out) / out_rate - 1.0) < 0.05
    spectrum = np.abs(np.fft.rfft(out))
    assert abs(np.argmax(spectrum) * out_rate / len(out) - 440) < 3
    assert np.abs(out[out_rate // 10 :]).max() == pytest.approx(10000, rel=0.05)


@pytest.mark.parametrize("in_rate,out_rate", [(8000, 16000), (24000, 8000)])
def test_resampler_never_holds_back_more_than_a_few_ms(in_rate, out_rate):
    resampler = StreamResampler(in_rate, out_rate)
    produced = 0
    for i in range(50):
        produced += len(resampler.process(bytes(in_rate // 50 * 2))) // 2
        assert (i + 1) * 0.02 - produced / out_rate < 0.005


def test_downsampling_removes_what_would_alias():
    out = stream(StreamResampler(24000, 8000), tone(5000, 24000), 960)
    assert np.abs(out[800:]).max() < 200


def test_odd_byte_is_carried_between_chunks():
    data = tone(440, 24000, 0.1)
    whole = StreamResampler(24000, 8000).process(data)
    assert stream(StreamResampler(24000, 8000), data, 333).tobytes() == whole


def test_reset_forgets_buffered_audio():
    resampler = StreamResampler(24000, 8000)
    resampler.process(tone(440, 24000, 0.1) + b"\x01")
    resampler.reset()
    assert resampler.process(bytes(960)) == bytes(320)
