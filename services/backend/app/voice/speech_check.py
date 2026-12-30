"""Catches slips that make the agent sound like a machine. Pure functions, no I/O.

A slip is never put right aloud: the model gets a silent note before its next turn, and the slip is
counted in the call log.
"""

import re
from collections import deque
from dataclasses import dataclass

from app.voice.sounds import Language

_H = r"(?:hoon|hoo|hun|hu|hoonga|hunga)"
# "karta hoon", "dekh raha hoon", "bataunga". "Hoon" is only ever said about oneself, so the word
# before it shows the speaker's gender.
_MALE = re.compile(
    rf"\b(?:\w+(?:ta|tha)|raha|gaya|chuka|sakta|paaya|krta|rha|skta)\s+{_H}\b"
    r"|\b(?:main|mai|mein)\s+(?:\w+\s+){0,4}\w+(?:oonga|unga|aunga|aoonga)\b"
    r"|(?:\w*ता|रहा|गया|चुका|सकता|पाया)\s+(?:हूँ|हूं|हुँ|हुं)"
    r"|[\u0900-\u097F]*(?:ऊँगा|ऊंगा|ूँगा|ूंगा)",
    re.IGNORECASE,
)
_CLICHE = re.compile(
    r"^\W*(?:great|perfect|awesome|wonderful|fantastic|excellent|certainly|absolutely)\b"
    r"|\bhave a (?:great|good|nice|lovely) day\b|\bthank you for (?:calling|speaking)\b"
    r"|^\W*(?:ग्रेट|परफेक्ट|ऑसम)(?![\u0900-\u097F])"
    r"|\b(?:sahayata|utsuk|silsile mein|sampark karenge)\b|सहायता|उत्सुक|सिलसिले में",
    re.IGNORECASE,
)
_WORDS = re.compile(r"[\w\u0900-\u097F]+")
SAME_OPENING_LIMIT = 3


@dataclass(frozen=True)
class Slip:
    kind: str
    note: str


_PREFIX = "[System note, not the caller. Do not answer it or mention it.] "
MALE = Slip(
    "male_grammar",
    _PREFIX + "You are a woman and just used a man's verb form. From now on every verb about"
    " yourself ends the feminine way: rahi hoon, sakti hoon, karti hoon, karungi.",
)
CLICHE = Slip(
    "cliche",
    _PREFIX + "Your last reply had a call-centre phrase. Stay in the caller's own language and go"
    " straight to the point, with no praise word in front.",
)
REPEATED = Slip(
    "repeated_opening",
    _PREFIX + "Your last replies all began the same way. Begin the next one directly with the"
    " answer.",
)


class SpeechCheck:
    """One per call."""

    def __init__(self) -> None:
        self._openings: deque[str] = deque(maxlen=SAME_OPENING_LIMIT)

    def check_sentence(self, sentence: str, language: Language) -> list[Slip]:
        found = []
        if _MALE.search(sentence):
            found.append(MALE)
        if language == "hi" and _CLICHE.search(sentence):
            found.append(CLICHE)
        return found

    def check_opening(self, sentence: str) -> Slip | None:
        """Call with the first sentence of each agent turn."""
        word = next(iter(_WORDS.findall(sentence.casefold())), "")
        if not word:
            return None
        self._openings.append(word)
        if len(self._openings) == SAME_OPENING_LIMIT and len(set(self._openings)) == 1:
            self._openings.clear()
            return REPEATED
        return None
