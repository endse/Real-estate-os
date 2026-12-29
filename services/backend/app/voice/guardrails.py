"""Runtime grounding checks for agent speech. Pure functions, no I/O.

Designed conservatively: a false alarm disrupts a good call, so only clear
contradictions of verified tool state are flagged.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any


@dataclass(frozen=True)
class GuardViolation:
    kind: str
    error_code: str
    instruction: str


_QUESTION_WORDS = re.compile(
    r"\b(?:kar\s+doon|karoon|karun|chahenge|chahengi|should\s+i|shall\s+i|would\s+you"
    r"|kya\s+main|book\s+karun|confirm\s+karun)\b"
    r"|कर\s+दूँ|कर(?:ूं|ूँ)(?!गी)|चाहेंगे",
    re.IGNORECASE,
)
_BOOKING_NEGATION = re.compile(
    r"\b(?:not\s+booked|not\s+yet|not\s+confirmed|nahi\s+hu[ai]|nahin\s+hu[ai]"
    r"|book\s+nahi|confirm\s+nahi|abhi\s+book\s+nahi)\b"
    r"|बुक\s+नहीं|कन्फर्म\s+नहीं|नहीं\s+हु(?:आ|ई)",
    re.IGNORECASE,
)
_BOOKING_CLAIM = re.compile(
    r"\b(?:visit|slot|appointment|booking)\b.{0,30}"
    r"\b(?:is\s+booked|is\s+confirmed|has\s+been\s+booked|has\s+been\s+confirmed"
    r"|book\s+ho\s+gay[ai]|confirm\s+ho\s+gay[ai]|book\s+kar\s+diy[ai]|confirm\s+kar\s+diy[ai])\b"
    r"|\b(?:it\s+is\s+booked|i\s+have\s+booked|we\s+have\s+booked)\b"
    r"|\b(?:booking\s+)?reference(?:\s+number)?\s+(?:is|hai)\b"
    r"|(?:विज़िट|विजिट|बुकिंग|स्लॉट).{0,25}(?:बुक\s+हो\s+ग(?:या|ई)|कन्फर्म\s+हो\s+ग(?:या|ई)|बुक\s+कर\s+दि(?:या|ई))",
    re.IGNORECASE,
)

_TEAM_MENTION = re.compile(
    r"\b(?:team|salesperson|sales\s+person|executive|woh|wo|hamare|our\s+team|someone)\b"
    r"|टीम|हमारे|वो\s+आप",
    re.IGNORECASE,
)
_AI_CALLBACK_PROMISE = re.compile(
    r"\bmain\b.{0,25}\b(?:baad\s+mein|dobara|phir|fir|kal|shaam|subah|aapko)\b.{0,25}"
    r"\bcall\s+kar(?:ungi|oongi|ti\s+hoon)\b"
    r"|\bmain\s+(?:aapko\s+)?(?:call|callback)\s+kar(?:ungi|oongi)\b"
    r"|\bi(?:\s+will|['’]ll)\s+(?:call|ring)\s+you\s+back\b"
    r"|मैं.{0,25}(?:कॉल|फोन)\s+कर(?:ूँगी|ूंगी)",
    re.IGNORECASE,
)

_IN_PERSON_MEETING = re.compile(
    r"\b(?:hum|main)\s+(?:aapse\s+)?mil(?:te\s+hain|enge|ungi|oongi)\b"
    r"|\b(?:i|we)(?:\s+will|['’]ll)\s+meet\s+you\s+(?:at|there|on)\b"
    r"|(?:हम|मैं)\s+(?:आपसे\s+)?मिल(?:ते\s+हैं|ेंगे|ूँगी|ूंगी)",
    re.IGNORECASE,
)

_CALLER_DAY_TIME = re.compile(
    r"\b(?:tomorrow|today|kal|parson|monday|tuesday|wednesday|thursday|friday|saturday|sunday"
    r"|aaj|subah|shaam|dopahar|morning|afternoon|evening|baje|o'clock|am|pm)\b"
    r"|कल|परसों|आज|सुबह|शाम|दोपहर|बजे",
    re.IGNORECASE,
)
_SLOT_UNAVAILABLE = re.compile(
    r"\b(?:time|slot|day|that)\b.{0,25}\b(?:not\s+available|unavailable|is\s+full"
    r"|already\s+booked|no\s+slots?)\b"
    r"|\b(?:slot|time|samay|waqt)\b.{0,25}\b(?:available\s+nahi|khali\s+nahi"
    r"|full\s+hai|book\s+ho\s+chuka)\b"
    r"|\b(?:slot|baje\s+ka\s+(?:time|samay|waqt))\b.{0,25}\bnahi\s+hai\b"
    r"|(?:स्लॉट|समय|वक्त).{0,25}(?:उपलब्ध\s+नहीं|खाली\s+नहीं)"
    r"|(?:स्लॉट|बजे\s+का\s+(?:समय|टाइम|वक्त)).{0,25}नहीं\s+है",
    re.IGNORECASE,
)
# "Aapke paas time nahi hai": the caller is busy. It says nothing about visit slots.
_CALLERS_OWN_TIME = re.compile(
    r"\baap\s?ke\s+paas\b.{0,20}\b(?:time|samay|waqt)\b|आपके\s+पास.{0,20}(?:समय|टाइम|वक्त)",
    re.IGNORECASE,
)

_RELATIVE_DAYS = {
    **dict.fromkeys(("today", "aaj", "आज"), 0),
    **dict.fromkeys(("tomorrow", "kal", "कल"), 1),
    **dict.fromkeys(("parson", "परसों"), 2),
}
_WEEKDAYS = {
    word: number
    for number, words in enumerate(
        (
            ("monday", "somvaar", "somwar", "सोमवार", "मंडे"),
            ("tuesday", "mangalvaar", "mangalwar", "मंगलवार", "ट्यूजडे"),
            ("wednesday", "budhvaar", "budhwar", "बुधवार", "वेडनेसडे"),
            ("thursday", "guruvaar", "guruwar", "गुरुवार", "थर्सडे"),
            ("friday", "shukravaar", "shukrawar", "शुक्रवार", "फ्राइडे"),
            ("saturday", "shanivaar", "shaniwar", "शनिवार", "सैटरडे"),
            ("sunday", "ravivaar", "raviwar", "itvaar", "itwar", "रविवार", "इतवार", "संडे"),
        )
    )
    for word in words
}
# A calendar date is not worked out here: after one, any checked day counts.
_DATE_WORDS = (
    "tarikh", "तारीख", "january", "february", "march", "april", "june", "july", "august",
    "september", "october", "november", "december",
)  # fmt: skip
_DAY_WORD = re.compile(
    r"(?<![\w\u0900-\u097F])(?:"
    + "|".join([*_RELATIVE_DAYS, *_WEEKDAYS, *_DATE_WORDS])
    + r")(?![\w\u0900-\u097F])",
    re.IGNORECASE,
)

_UNCONFIRMED_BOOKING_NOTE = (
    "[System note, not the caller] You claimed a visit is booked, but book_visit has not"
    " confirmed a booking yet. Clarify in one short natural sentence in the caller's language"
    " that it is not booked yet, and confirm or call book_visit."
)
_UNVERIFIED_CALLBACK_NOTE = (
    "[System note, not the caller] Do not promise that you personally will call back unless"
    " create_follow_up returned who='ai'. Clarify briefly in one natural sentence in the caller's"
    " language that the team will call back (or record the callback first)."
)
_IN_PERSON_NOTE = (
    "[System note, not the caller] You are an AI phone assistant and cannot meet the caller in"
    " person. Clarify briefly in one natural sentence in the caller's language that the sales"
    " team will meet them at the site."
)
_UNCHECKED_DAY_NOTE = (
    "[System note, not the caller] You said a visit time is unavailable without calling"
    " find_visit_slots for that specific day. Call find_visit_slots with day='YYYY-MM-DD' right"
    " now and tell the caller the real open times in their language."
)


class CallGuard:
    """Tracks verified tool state for one call and flags clear agent fabrications."""

    def __init__(
        self, known_visits: Iterable[dict[str, str]] = (), today: date | None = None
    ) -> None:
        """`known_visits` were booked before this call. Without `today`, any checked day counts."""
        self.visit_booked = False
        self.booking_pending = False
        self.known_visits = list(known_visits)
        self.ai_callback_scheduled = False
        self.days_checked: set[tuple[str, str]] = set()  # (property id, ISO day)
        self.no_slots_for: set[str] = set()  # property ids with no open time at all
        self.caller_asked_day_or_time = False
        self._today = today
        self._heard = ""  # recent caller words, which arrive in fragments
        self._asked_days: frozenset[str] = frozenset()
        self._properties: dict[str, str] = {}  # name -> id, from tool results
        self._property: str | None = None  # the one being discussed
        self._denied: tuple[frozenset[str], str | None] = (frozenset(), None)

    def heard_caller(self, text: str) -> None:
        if _CALLER_DAY_TIME.search(text):
            self.caller_asked_day_or_time = True
        self._heard = (self._heard + text)[-120:]
        self._property = self._named_property(self._heard) or self._property
        if found := list(_DAY_WORD.finditer(self._heard)):
            self._asked_days = self._days(found[-1].group())
            self._heard = self._heard[found[-1].end() :]

    def _days(self, text: str) -> frozenset[str]:
        """The ISO days a text names. A weekday can mean this week's or next week's."""
        days: set[str] = set()
        for match in _DAY_WORD.finditer(text) if self._today else ():
            word = match.group().casefold()
            if word in _RELATIVE_DAYS:
                ahead = [_RELATIVE_DAYS[word]]
            elif word in _WEEKDAYS:
                first = (_WEEKDAYS[word] - self._today.weekday()) % 7
                ahead = [first, first + 7]
            else:
                return frozenset()
            days.update((self._today + timedelta(days=n)).isoformat() for n in ahead)
        return frozenset(days)

    def _named_property(self, text: str) -> str | None:
        folded = text.casefold()
        found = [(folded.rfind(name), ref) for name, ref in self._properties.items()]
        at, ref = max(found, default=(-1, None))
        return ref if at >= 0 else None

    def _learn_properties(self, value: Any) -> None:
        if isinstance(value, list | tuple):
            for item in value:
                self._learn_properties(item)
        elif isinstance(value, dict):
            name, ref = value.get("name"), value.get("property_id")
            if isinstance(name, str) and name.strip() and isinstance(ref, str):
                self._properties[name.strip().casefold()] = ref
            for item in value.values():
                self._learn_properties(item)

    def _day_checked(self, days: frozenset[str], ref: str | None) -> bool:
        if ref in self.no_slots_for or (ref is None and self.no_slots_for):
            return True
        return any(
            (ref is None or checked == ref) and (not days or day in days)
            for checked, day in self.days_checked
        )

    def _booking_known(self, sentence: str) -> bool:
        """Whether a visit exists that this claim can be about."""
        if self.visit_booked:
            return True
        if not self.booking_pending:
            return bool(self.known_visits)
        # A new visit awaits a yes: only a claim that names an earlier one is about that one.
        folded = sentence.casefold()
        return any(
            word and word.casefold() in folded
            for visit in self.known_visits
            for word in (visit.get("property"), visit.get("reference"))
        )

    def record_tool(self, name: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        self._learn_properties(result)
        ref = args.get("property_id") if isinstance(args, dict) else None
        if isinstance(ref, str) and ref:
            self._property = ref
        if name == "book_visit":
            self.visit_booked = self.visit_booked or result.get("booked") is True
            self.booking_pending = not self.visit_booked
            starts_at = args.get("starts_at") if isinstance(args, dict) else None
            if result.get("code") == "slot_taken" and isinstance(starts_at, str):
                self.days_checked.add((self._property or "", starts_at[:10]))
        elif name == "get_caller_context":
            if isinstance(visits := result.get("booked_visits"), list):
                self.known_visits = visits
        elif name == "create_follow_up" and result.get("recorded") is True:
            if result.get("who") == "ai":
                self.ai_callback_scheduled = True
        elif name == "find_visit_slots":
            if "error" not in result and result.get("status") == "no_open_slots":
                self.no_slots_for.add(self._property or "")
            day = args.get("day") if isinstance(args, dict) else None
            if isinstance(day, str) and day.strip() and "error" not in result:
                day = day.strip()
                # Once the day they asked for was checked, the talk has moved on to this one.
                if self._asked_days and self._day_checked(self._asked_days, self._property):
                    self._asked_days = frozenset({day})
                self.days_checked.add((self._property or "", day))

    def _denial(self, sentence: str) -> tuple[frozenset[str], str | None]:
        """The days and property a denial is about."""
        days = self._days(sentence) or self._asked_days
        return days, self._named_property(sentence) or self._property

    def is_resolved(self, kind: str) -> bool:
        if kind == "unconfirmed_booking":
            return self.visit_booked or (bool(self.known_visits) and not self.booking_pending)
        if kind == "unverified_ai_callback":
            return self.ai_callback_scheduled
        if kind == "unchecked_day_unavailable":
            return self._day_checked(*self._denied)
        return False

    def check_sentence(self, sentence: str) -> GuardViolation | None:
        stripped = sentence.strip()
        if not stripped:
            return None
        is_question = stripped.endswith("?") or bool(_QUESTION_WORDS.search(stripped))

        if (
            not self._booking_known(stripped)
            and not is_question
            and not _BOOKING_NEGATION.search(stripped)
            and _BOOKING_CLAIM.search(stripped)
        ):
            return GuardViolation(
                "unconfirmed_booking",
                "unconfirmed booking claimed",
                _UNCONFIRMED_BOOKING_NOTE,
            )

        if (
            not self.ai_callback_scheduled
            and not is_question
            and not _TEAM_MENTION.search(stripped)
            and _AI_CALLBACK_PROMISE.search(stripped)
        ):
            return GuardViolation(
                "unverified_ai_callback",
                "unverified callback promised",
                _UNVERIFIED_CALLBACK_NOTE,
            )

        if not _TEAM_MENTION.search(stripped) and _IN_PERSON_MEETING.search(stripped):
            return GuardViolation(
                "ai_in_person_meeting",
                "ai claimed in-person meeting",
                _IN_PERSON_NOTE,
            )

        if (
            self.caller_asked_day_or_time
            and not is_question
            and _SLOT_UNAVAILABLE.search(stripped)
            and not _CALLERS_OWN_TIME.search(stripped)
            and not self._day_checked(*(denied := self._denial(stripped)))
        ):
            self._denied = denied
            return GuardViolation(
                "unchecked_day_unavailable",
                "availability denied without day check",
                _UNCHECKED_DAY_NOTE,
            )

        return None
