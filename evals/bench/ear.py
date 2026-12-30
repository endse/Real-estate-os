"""What the caller hears, and when: agent audio placed on the playback timeline."""

from dataclasses import dataclass, field

from audio import FRAME_BYTES, FRAME_S, frames, is_loud


@dataclass
class Frame:
    t: float  # when it starts playing (agent) or was sent (caller)
    pcm: bytes
    loud: bool


@dataclass
class Utterance:
    """One thing the caller said."""

    kind: str  # say, pause, interrupt or murmur
    text: str
    lookup: bool = False
    start: float = 0.0
    end: float = 0.0  # end of the last voiced frame
    gap_start: float | None = None  # pause: end of the first part
    part2_start: float | None = None


@dataclass
class Ear:
    agent: list[Frame] = field(default_factory=list)
    clears: list[float] = field(default_factory=list)
    play_end: float = 0.0

    def media(self, now: float, pcm: bytes) -> None:
        start = max(self.play_end, now)
        for index, frame in enumerate(frames(pcm)):
            self.agent.append(Frame(start + index * FRAME_S, frame, is_loud(frame)))
        self.play_end = start + len(pcm) / FRAME_BYTES * FRAME_S

    def clear(self, now: float) -> None:
        """Audio that has not started playing is never heard."""
        while self.agent and self.agent[-1].t >= now:
            self.agent.pop()
        self.play_end = now
        self.clears.append(now)

    def last_loud_end(self, now: float) -> float | None:
        for frame in reversed(self.agent):
            if frame.loud and frame.t <= now:
                return min(frame.t + FRAME_S, now)
        return None

    def talking_for(self, now: float, bridge_s: float = 0.5) -> float:
        """How long the agent's current run of speech has lasted; 0 if it is quiet."""
        first = None
        for frame in reversed(self.agent):
            if not frame.loud or frame.t > now:
                continue
            edge = now if first is None else first
            if edge - (frame.t + FRAME_S) > bridge_s:
                break
            first = frame.t
        return 0.0 if first is None else now - first
