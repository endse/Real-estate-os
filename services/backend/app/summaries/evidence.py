"""Keeps only what the caller can be shown to have said. The model's word is never enough."""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from app.domain.calls import Turn
from app.domain.leads import Requirements
from app.summaries.client import ModelSummary

FIELDS = (
    "city",
    "locality",
    "property_type",
    "bhk",
    "budget_min_inr",
    "budget_max_inr",
    "purpose",
    "timeline",
)
_NEED_A_NUMBER = {"bhk", "budget_min_inr", "budget_max_inr"}
MAX_SUMMARY = 1500
MAX_LINE = 300
MAX_OBJECTIONS = 10


@dataclass(frozen=True)
class Verified:
    summary: str
    interest: str
    requirements: list[dict[str, Any]]
    """{"field", "value", "quote", "turn"}"""
    objections: list[dict[str, Any]]
    """{"text", "quote", "turn"}"""
    next_step: str | None


def normalise(value: str) -> str:
    """NFKC, casefolded, with each run of punctuation and space as one space.

    A point or comma between digits stays, so "5 crore" is not found in "1.5 crore".
    """
    value = unicodedata.normalize("NFKC", value).casefold()
    kept = []
    for index, char in enumerate(value):
        category = unicodedata.category(char)
        if category == "Cf":  # joiners, which Hindi text may or may not carry
            continue
        in_number = (
            char in ".,"
            and 0 < index < len(value) - 1
            and value[index - 1].isdigit()
            and value[index + 1].isdigit()
        )
        separator = char.isspace() or (category[0] in "PZC" and not in_number)
        kept.append(" " if separator else char)
    return " ".join("".join(kept).split())


_NUMBER_WORDS = frozenset(
    normalise(
        # English
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
        " sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty"
        " ninety hundred single double triple"
        # Romanised Hindi
        " ek do teen tin char chaar paanch panch che chhe chah chhah saat aath nau das gyarah"
        " barah baarah terah chaudah pandrah solah satrah atharah unnis bees pachis pachees"
        " pacchis tees paintis paintees chalis chalees paintalis paintalees pachas pachaas pachpan"
        " saath sattar pachattar pachhattar assi pachasi nabbe nabbey pachanve sau dedh dhai"
        " adhai sawa sava saade sade sadhe paune pone"
        # Devanagari
        " एक दो तीन चार पांच पाँच छह छः छे सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह पन्द्रह सोलह"
        " सत्रह अठारह उन्नीस बीस पच्चीस तीस पैंतीस चालीस पैंतालीस पचास पचपन साठ पैंसठ सत्तर"
        " पचहत्तर अस्सी पचासी नब्बे पचानवे सौ डेढ़ ढाई अढ़ाई सवा साढ़े पौने"
    ).split()
)


def _has_number(quote: str) -> bool:
    return any(c.isdigit() for c in quote) or not _NUMBER_WORDS.isdisjoint(quote.split())


def _evidence(turns: Sequence[Turn], turn: int, quote: str) -> str | None:
    """The normalised quote, if those words are in that caller turn."""
    if not 0 <= turn < len(turns) or turns[turn].speaker != "caller":
        return None
    wanted = normalise(quote)
    # Whole words only, so "do" is not found inside "window".
    if not wanted or f" {wanted} " not in f" {normalise(turns[turn].text)} ":
        return None
    return wanted


def _value(field: str, value: Any) -> Any:
    if value is None or isinstance(value, bool):
        return None
    try:
        return getattr(Requirements(**{field: value}), field)
    except ValidationError:
        return None


def _clean(value: str | None, limit: int) -> str:
    return (value or "").replace("\x00", "").strip()[:limit]


def verify(result: ModelSummary, turns: Sequence[Turn]) -> Verified:
    requirements: dict[str, dict[str, Any]] = {}
    for field in FIELDS:
        claim = result.requirements.get(field)
        if claim is None:
            continue
        quote = _evidence(turns, claim.turn, claim.quote)
        if quote is None or (field in _NEED_A_NUMBER and not _has_number(quote)):
            continue
        value = _value(field, claim.value)
        if value is not None:
            requirements[field] = {
                "field": field,
                "value": value,
                "quote": _clean(claim.quote, MAX_LINE),
                "turn": claim.turn,
            }
    low, high = requirements.get("budget_min_inr"), requirements.get("budget_max_inr")
    if low and high and low["value"] > high["value"]:
        del requirements["budget_min_inr"], requirements["budget_max_inr"]

    objections = [
        {
            "text": _clean(item.text, MAX_LINE),
            "quote": _clean(item.quote, MAX_LINE),
            "turn": item.turn,
        }
        for item in result.objections
        if _clean(item.text, MAX_LINE) and _evidence(turns, item.turn, item.quote)
    ]
    return Verified(
        summary=_clean(result.summary, MAX_SUMMARY),
        interest=result.interest,
        requirements=list(requirements.values()),
        objections=objections[:MAX_OBJECTIONS],
        next_step=_clean(result.next_step, MAX_LINE) or None,
    )
