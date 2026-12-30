"""What a simulated caller can do in one turn."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Say:
    text: str
    lookup: bool = False  # the agent has to search before it can answer


@dataclass(frozen=True)
class Pause:
    """One sentence with a silent gap in the middle."""

    part1: str
    gap_s: float
    part2: str
    lookup: bool = False


@dataclass(frozen=True)
class Interrupt:
    text: str
    after_s: float  # once the agent has been talking this long
    lookup: bool = False


@dataclass(frozen=True)
class Murmur:
    text: str = "हम्म"
    after_s: float = 1.5


@dataclass(frozen=True)
class Silence:
    seconds: float


Beat = Say | Pause | Interrupt | Murmur | Silence


def say(text: str, lookup: bool = False) -> Say:
    return Say(text, lookup)


@dataclass(frozen=True)
class Scenario:
    name: str
    voice: str
    lang: str  # hi, hinglish or en
    goal: str  # what a good agent does, for the judge
    beats: tuple[Beat, ...]
    booking: bool = False  # counted in the booking rate
