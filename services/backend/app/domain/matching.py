"""Which listings suit a caller. The backend decides; the voice model only reads the result."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.domain.properties import PROPERTY_COLUMNS, Property

_ALIASES = {"gurgaon": "gurugram", "bangalore": "bengaluru"}
_LAKH = 100_000
_CRORE = 10_000_000
_ONES = (
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen"
    " sixteen seventeen eighteen nineteen"
).split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def number_words(number: int) -> str:
    """0 to 9999 in English words, for voice models that misread digits or Hindi number words."""
    if number < 20:
        return _ONES[number]
    if number < 100:
        tens, ones = divmod(number, 10)
        return _TENS[tens - 2] + (f"-{_ONES[ones]}" if ones else "")
    if number < 1000:
        hundreds, rest = divmod(number, 100)
        return f"{_ONES[hundreds]} hundred" + (f" {number_words(rest)}" if rest else "")
    if number < 10000:
        thousands, rest = divmod(number, 1000)
        return f"{_ONES[thousands]} thousand" + (f" {number_words(rest)}" if rest else "")
    return str(number)


def price_words(price: str) -> str:
    """ "72.5 lakh" as "seventy-two point five lakh": voice models misread Hindi numerals."""
    match = re.fullmatch(r"([0-9]{1,3})(?:\.([0-9]+))? (lakh|crore)", price)
    if not match:
        return price
    whole, decimals, unit = match.groups()
    point = f" point {' '.join(_ONES[int(d)] for d in decimals)}" if decimals else ""
    return f"{number_words(int(whole))}{point} {unit}"


def format_price_spoken(price_inr: int) -> str:
    """Whole rupees as English words, e.g. 9_000_000 -> 'ninety lakh'."""
    return price_words(format_price_inr(price_inr))


class SearchQuery(BaseModel):
    """Only what the caller actually said."""

    model_config = ConfigDict(extra="forbid")

    city: str | None = Field(None, max_length=60)
    locality: str | None = Field(None, max_length=80)
    bhk: int | None = Field(None, ge=1, le=10)
    max_price_inr: int | None = Field(None, gt=0)
    min_price_inr: int | None = Field(None, ge=0)
    property_type: Literal["apartment", "builder_floor", "villa", "plot"] | None = None
    purpose: Literal["live_in", "investment"] | None = None


@dataclass(frozen=True)
class Match:
    property: Property
    price_verified: bool
    price_spoken: str
    reasons: list[str]
    differs_on: list[str] = field(default_factory=list)
    """Names of the SearchQuery fields this listing does not meet. Empty for a real match."""


@dataclass(frozen=True)
class SearchResult:
    results: list[Match]
    closest: Match | None = None
    """Set only when nothing matched. It is not an exact match and must be described so."""


def _indian_digits(amount: int) -> str:
    digits = str(amount)
    head, tail = digits[:-3], digits[-3:]
    groups = []
    while head:
        groups.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([*groups, tail])


def format_price_inr(price: int) -> str:
    """ "85 lakh", "72.5 lakh", "1.2 crore". Exact rupees when a short form would round."""
    for unit, word in ((_CRORE, "crore"), (_LAKH, "lakh")):
        if price >= unit and price % (unit // 100) == 0:
            whole, hundredths = divmod(price // (unit // 100), 100)
            fraction = f".{hundredths:02d}".rstrip("0") if hundredths else ""
            return f"{whole}{fraction} {word}"
    return f"{_indian_digits(price)} rupees"


def _place(value: str) -> str:
    folded = value.strip().casefold()
    for alias, name in _ALIASES.items():
        folded = folded.replace(alias, name)
    return folded


def _city_spellings(city: str) -> list[str]:
    name = _place(city)
    return [name, *(alias for alias, target in _ALIASES.items() if target == name)]


def _in_locality(asked: str, locality: str) -> bool:
    """ "Sohna" finds "Sohna Road", but "Sector 8" does not find "Sector 82"."""
    pattern = rf"(?<![0-9]){re.escape(_place(asked))}(?![0-9])"
    return re.search(pattern, _place(locality)) is not None


def _mismatches(item: Property, q: SearchQuery) -> list[str]:
    checks = {
        "city": q.city and _place(q.city) != _place(item.city),
        "locality": q.locality and not _in_locality(q.locality, item.locality),
        "bhk": q.bhk is not None and q.bhk != item.bhk,
        "max_price_inr": q.max_price_inr is not None and item.price_inr > q.max_price_inr,
        "min_price_inr": q.min_price_inr is not None and item.price_inr < q.min_price_inr,
        "property_type": q.property_type and q.property_type != item.property_type,
        "purpose": q.purpose and q.purpose not in item.purposes,
    }
    return [name for name, failed in checks.items() if failed]


def _reasons(item: Property, q: SearchQuery, differs: list[str]) -> list[str]:
    reasons = []
    if q.bhk is not None:
        if "bhk" not in differs:
            reasons.append(f"{item.bhk} BHK as asked")
        elif item.bhk is not None:
            reasons.append(f"{item.bhk} BHK instead of {q.bhk}")
    if q.locality and q.locality.strip():
        prefix = "outside the asked area, in" if "locality" in differs else "in"
        reasons.append(f"{prefix} {item.locality}")
    if q.property_type:
        kind = item.property_type.replace("_", " ")
        suffix = "instead" if "property_type" in differs else "as asked"
        reasons.append(f"{kind} {suffix}")
    if q.max_price_inr is not None:
        gap = q.max_price_inr - item.price_inr
        if gap == 0:
            reasons.append("exactly at budget")
        else:
            side = "under" if gap > 0 else "over"
            reasons.append(f"{format_price_inr(abs(gap))} {side} budget")
    if "min_price_inr" in differs:
        reasons.append(f"{format_price_inr(q.min_price_inr - item.price_inr)} below the range")
    if "purpose" in differs:
        reasons.append("not listed for that purpose")
    return reasons


async def search(
    connection: AsyncConnection,
    org_id: UUID,
    query: SearchQuery,
    now: datetime,
    limit: int = 3,
) -> SearchResult:
    """Published, available listings only. If none match, the closest one in the same city."""
    q = query.model_copy(
        update={
            "city": (query.city or "").strip() or None,
            "locality": (query.locality or "").strip() or None,
        }
    )
    if q.locality:
        cities = await connection.scalars(
            text("SELECT DISTINCT city FROM properties WHERE org_id = :org AND published"),
            {"org": org_id},
        )
        if _place(q.locality) in {_place(city) for city in cities}:
            # The model often sends a city as the locality, which would hide every listing there.
            q = q.model_copy(update={"locality": None, "city": q.city or q.locality})
    fresh_days = await connection.scalar(
        text("SELECT price_fresh_days FROM organizations WHERE id = :org"), {"org": org_id}
    )
    # The city is filtered here, so neither matches nor the closest option can leave it.
    rows = await connection.execute(
        text(
            f"SELECT {PROPERTY_COLUMNS} FROM properties WHERE org_id = :org AND published"
            " AND available AND (CAST(:cities AS text[]) IS NULL"
            " OR lower(btrim(city)) = ANY(CAST(:cities AS text[]))) ORDER BY external_ref"
        ),
        {"org": org_id, "cities": _city_spellings(q.city) if q.city else None},
    )
    listings = [Property(**row._mapping) for row in rows]

    def fresh(item: Property) -> bool:
        verified = item.price_verified_at
        return verified is not None and now - verified <= timedelta(days=fresh_days)

    def match(item: Property) -> Match:
        differs = _mismatches(item, q)
        return Match(
            item,
            fresh(item),
            format_price_inr(item.price_inr),
            _reasons(item, q, differs),
            differs,
        )

    matches = [item for item in listings if not _mismatches(item, q)]
    if matches:
        # Confirmed prices first, then closest to the top of the budget, else cheapest.
        matches.sort(key=lambda i: (not fresh(i), -i.price_inr if q.max_price_inr else i.price_inr))
        return SearchResult([match(item) for item in matches[: max(1, limit)]])

    def distance(item: Property) -> tuple:
        budget = q.max_price_inr or q.min_price_inr
        gap = abs(item.price_inr - budget) / budget if budget else 0.0
        bhk_gap = abs((item.bhk or 0) - q.bhk) if q.bhk else 0
        return (len(_mismatches(item, q)), bhk_gap, gap, not fresh(item))

    nearby = [item for item in listings if "city" not in _mismatches(item, q)]
    return SearchResult([], match(min(nearby, key=distance)) if nearby else None)
