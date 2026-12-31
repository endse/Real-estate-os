"""Measurements at the caller's ear. Pure functions over timestamps and 20 ms frames."""

from pathlib import Path

from audio import FRAME_BYTES, FRAME_S, RATE, frames, is_loud, read_wav
from ear import Frame, Utterance

TURN_KINDS = ("say", "pause", "interrupt")
OVERLAP_S = 0.2
LATE_REPLY_S = 2.0
SLACK = 1e-6


def clip_frames(code_root: Path) -> set[bytes]:
    """The 20 ms frames of the gateway's own sound clips, without the silent ones."""
    found: set[bytes] = set()
    folder = code_root / "services" / "backend" / "app" / "voice" / "sounds"
    for path in sorted(folder.glob("**/*.wav")):
        samples, rate = read_wav(path)
        if rate != RATE or samples.ndim != 1:
            raise ValueError(f"{path.name}: clips must be 8 kHz mono PCM16")
        found.update(f for f in frames(samples.tobytes()) if len(f) == FRAME_BYTES and is_loud(f))
    return found


def _reply(loud: list[float], end: float, until: float) -> tuple[float | None, bool]:
    """Milliseconds from the caller's end to the agent's first loud frame before `until`.

    The second value says the agent was already talking when the caller finished.
    """
    if any(end - OVERLAP_S <= t < end - SLACK for t in loud):
        return None, True
    first = next((t for t in loud if end - SLACK <= t < until), None)
    return (None if first is None else round((first - end) * 1000, 1)), False


def _dead_air(loud: list[float], end: float, until: float) -> float:
    """The longest silence from the caller's end to the agent's last word before `until`."""
    heard = [t for t in loud if end - SLACK <= t < until]
    if not heard:
        return round((until - end) * 1000, 1)
    edges = [end, *(t + FRAME_S for t in heard)]
    return round(max(max(0.0, t - edge) for edge, t in zip(edges, heard, strict=False)) * 1000, 1)


def _stop_ms(loud: list[float], start: float, bridge_s: float = 0.3) -> float | None:
    """From the start of the caller's speech to the agent's last loud frame of that run."""
    if not any(start - bridge_s <= t <= start for t in loud):
        return None  # the agent was not talking
    last = start
    for t in loud:
        if t + FRAME_S <= start:
            continue
        if t - last > bridge_s:
            break
        last = t + FRAME_S
    return round(max(0.0, last - start) * 1000, 1)


def _murmur(loud: list[float], clears: list[float], start: float) -> dict:
    """Cut off: the agent falls quiet within 1.5 s of the murmur and stays so for over 2 s."""
    if not any(start - 0.3 <= t <= start for t in loud):
        return {"tested": False}
    last = start
    cut = False
    for t in [*(t for t in loud if t >= start - SLACK), float("inf")]:
        if last - start > 1.5:
            break
        if t - last > 2.0:
            cut = True
            break
        last = t + FRAME_S
    return {
        "tested": True,
        "cut_off": cut,
        "cleared": any(start <= c <= start + 1.5 for c in clears),
    }


def measure(
    agent: list[Frame],
    utterances: list[Utterance],
    clips: set[bytes],
    end: float,
    clears: list[float] | None = None,
) -> dict:
    loud = [f.t for f in agent if f.loud]
    speech = [f.t for f in agent if f.loud and f.pcm not in clips]
    turns, pauses, interrupts, murmurs = [], [], [], []
    for index, said in enumerate(utterances):
        if said.kind == "murmur":
            murmurs.append(_murmur(loud, clears or [], said.start))
            continue
        if said.kind not in TURN_KINDS:
            continue
        # A murmur does not end the turn it lands in.
        following = [u for u in utterances[index + 1 :] if u.kind != "murmur"]
        until = following[0].start if following else end
        reply, overlapped = _reply(loud, said.end, until)
        reply_speech, _ = _reply(speech, said.end, until)
        turns.append(
            {
                "kind": said.kind,
                "text": said.text,
                "lookup": said.lookup,
                "reply_ms": reply,
                "reply_speech_ms": reply_speech,
                "overlapped": overlapped,
                "no_reply": reply is None and not overlapped,
                "dead_air_ms": _dead_air(loud, said.end, until),
            }
        )
        if said.gap_start is not None and said.part2_start is not None:
            # To the end of the second half: starting as the caller resumes is a cut-in too.
            low, high = said.gap_start + 0.2, said.end - SLACK
            pauses.append(
                {
                    "talked_into": any(low <= t <= high for t in speech),
                    "late_reply": not overlapped and (reply is None or reply > LATE_REPLY_S * 1000),
                }
            )
        if said.kind == "interrupt" and (stop := _stop_ms(loud, said.start)) is not None:
            interrupts.append(stop)
    return {
        "turns": turns,
        "pauses": pauses,
        "interrupt_stop_ms": interrupts,
        "murmurs": murmurs,
        "longest_dead_air_ms": max((t["dead_air_ms"] for t in turns), default=None),
    }
