"""Stub property tools over sample data. Arguments come from the model and are untrusted."""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.voice.providers.base import ToolSpec

DATA_PATH = Path(__file__).parent / "sample_properties.json"
MAX_RESULTS = 3


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArgs(ToolArgs):
    city: str | None = Field(None, max_length=60)
    locality: str | None = Field(None, max_length=60)
    bhk: int | None = Field(None, ge=1, le=10)
    max_price_inr: int | None = Field(None, gt=0, description="Rupees. 85 lakh is 8500000.")
    min_price_inr: int | None = Field(None, ge=0, description="Rupees. 1 crore is 10000000.")
    property_type: Literal["apartment", "builder_floor", "villa", "plot"] | None = None
    purpose: Literal["live_in", "investment"] | None = None


class DetailsArgs(ToolArgs):
    property_id: str = Field(max_length=40)


class EndCallArgs(ToolArgs):
    reason: str = Field(max_length=200)


_TOOLS: dict[str, tuple[type[ToolArgs], str]] = {
    "search_properties": (
        SearchArgs,
        "Search current listings. Pass only what the caller actually said.",
    ),
    "get_property_details": (DetailsArgs, "Get all verified details of one listing."),
    "end_call": (EndCallArgs, "End the call after the caller has said goodbye or asked to stop."),
}


def plain_schema(model: type[ToolArgs]) -> dict[str, Any]:
    """A plain JSON Schema that both vendors accept: no titles, defaults or null unions."""
    raw = model.model_json_schema()
    properties = {}
    for name, spec in raw["properties"].items():
        branch = next((b for b in spec.get("anyOf", []) if b.get("type") != "null"), spec)
        clean = {key: branch[key] for key in ("type", "enum") if key in branch}
        if "description" in spec:
            clean["description"] = spec["description"]
        properties[name] = clean
    return {"type": "object", "properties": properties, "required": raw.get("required", [])}


def invalid_arguments(exc: ValidationError) -> str:
    problems = "; ".join(
        f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors()
    )
    return f"Invalid arguments. {problems}"[:500]


class ToolRegistry:
    def __init__(self, data_path: Path = DATA_PATH) -> None:
        listings = json.loads(data_path.read_text(encoding="utf-8"))
        self._listings = {item["property_id"]: item for item in listings}

    def specs(self) -> list[ToolSpec]:
        return [ToolSpec(n, text, plain_schema(model)) for n, (model, text) in _TOOLS.items()]

    def execute(
        self, name: str, args: dict[str, Any], tool_call_id: str | None = None
    ) -> dict[str, Any]:
        """Always returns a dict; problems come back as {"error": ...}."""
        try:
            if name not in _TOOLS:
                return {"error": "Unknown tool."}
            parsed = _TOOLS[name][0].model_validate(args)
            if isinstance(parsed, SearchArgs):
                return self._search(parsed)
            if isinstance(parsed, DetailsArgs):
                listing = self._listings.get(parsed.property_id)
                return {"property": dict(listing)} if listing else {"error": "Unknown property id."}
            return {"ok": True}
        except ValidationError as exc:
            return {"error": invalid_arguments(exc)}
        except Exception as exc:
            return {"error": f"Tool failed ({type(exc).__name__})."}

    @staticmethod
    def _mismatches(item: dict, q: SearchArgs) -> list[str]:
        price = item["price_inr"]
        checks = {
            "city": q.city and q.city.strip().casefold() != item["city"].casefold(),
            "locality": q.locality
            and q.locality.strip().casefold() not in item["locality"].casefold(),
            "bhk": q.bhk is not None and q.bhk != item["bhk"],
            "max_price_inr": q.max_price_inr is not None and price > q.max_price_inr,
            "min_price_inr": q.min_price_inr is not None and price < q.min_price_inr,
            "property_type": q.property_type and q.property_type != item["property_type"],
            "purpose": q.purpose and q.purpose not in item["purposes"],
        }
        return [name for name, failed in checks.items() if failed]

    def _search(self, q: SearchArgs) -> dict[str, Any]:
        available = [item for item in self._listings.values() if item["available"]]
        place = (q.locality or "").strip().casefold()
        if place in {item["city"].casefold() for item in available}:
            # The model often sends a city as the locality, which would hide every listing there.
            q = q.model_copy(update={"locality": None, "city": q.city or q.locality})
        matches = [item for item in available if not self._mismatches(item, q)]
        if matches:
            # Confirmed prices first, then closest to the top of the budget, else cheapest.
            matches.sort(
                key=lambda i: (
                    not i["price_verified"],
                    -i["price_inr"] if q.max_price_inr else i["price_inr"],
                )
            )
            return {"results": [dict(item) for item in matches[:MAX_RESULTS]]}

        def distance(item: dict) -> tuple:
            budget = q.max_price_inr or q.min_price_inr
            gap = abs(item["price_inr"] - budget) / budget if budget else 0.0
            bhk_gap = abs((item["bhk"] or 0) - q.bhk) if q.bhk else 0
            return (len(self._mismatches(item, q)), bhk_gap, gap)

        # Never offer another city as "closest".
        nearby = [item for item in available if "city" not in self._mismatches(item, q)]
        response: dict[str, Any] = {"results": []}
        if nearby:
            best = min(nearby, key=distance)
            response["closest_option"] = {
                **best,
                "label": "Closest option, not an exact match.",
                "differs_on": self._mismatches(best, q),
            }
        return response
