"""Builds the voice session instructions from the prompt files."""

import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from string import Template
from typing import Any

from app.domain.matching import format_price_spoken
from app.settings import Settings
from app.voice.providers.base import SessionConfig, ToolSpec
from app.voice.sounds import clips_fit

PROMPT_DIR = Path(__file__).parent / "prompts"
# While the gateway plays "one moment" clips, the agent must not say it too.
_COVERED = {
    "wait_single": ", and nothing about checking or waiting: call the tool silently,"
    " the system covers any wait.",
    "wait_live": "and do not announce that you are looking: the system covers any wait.",
}
_NOT_COVERED = {
    "wait_single": ". Before a lookup, say in a very few words of your own, in the caller's"
    " language, that you are looking, then call the tool.",
    "wait_live": "then say in a very few words of your own, in the caller's language, that you are"
    " looking.",
}


@dataclass(frozen=True)
class CallContext:
    """What the backend knows when the phone rings. Only calls with a database have one."""

    agent_name: str
    org_name: str
    now: datetime
    """In the organisation's timezone."""
    known: dict[str, Any] = field(default_factory=dict)
    """From earlier contact with this caller ID, such as name and budget. Never notes."""
    outbound: bool = False
    """We rang them: after their enquiry, or for a follow-up."""
    purpose: str | None = None
    """Set only for a follow-up callback: why we are ringing. Untrusted text."""
    visits: list[dict[str, str]] = field(default_factory=list)
    """Upcoming booked visits for this lead: property, time, reference."""
    enquiry_message: str | None = None
    """Set only for an enquiry callback: what they wrote in the enquiry form. Untrusted text."""
    last_summary: str | None = None
    """Brief summary and next step from the most recent completed call. Untrusted text."""
    available_cities: tuple[str, ...] = ()
    """Distinct cities where this organisation has published, available listings."""


def spoken_known(known: dict[str, Any]) -> dict[str, Any]:
    """Formats rupee budgets into spoken Indian words so voice models do not misread digits."""
    formatted: dict[str, Any] = {}
    for key, value in known.items():
        if key == "budget_min_inr" and isinstance(value, int) and value > 0:
            formatted["budget_min"] = format_price_spoken(value)
        elif key == "budget_max_inr" and isinstance(value, int) and value > 0:
            formatted["budget_max"] = format_price_spoken(value)
        else:
            formatted[key] = value
    return formatted


def _who(name: object) -> str:
    """The question that opens a follow-up call. Only letters of the first name are used: the
    name may have come from a caller, and this goes into an instruction."""
    words = str(name or "").split()
    first = "".join(c for c in words[0] if unicodedata.category(c)[0] in "LM") if words else ""
    if first:
        return f'whether you are speaking to the person named "{first[:30]}"'
    return "whether you are speaking to the person who asked or agreed to get this call"


def _inbound_extra_context(context: CallContext) -> str:
    """Only says that there is more: someone else may be using this phone."""
    if not context.visits and not context.last_summary:
        return ""
    return (
        "\nEarlier visits or calls are on record for this number, withheld until the caller"
        " confirms who they are (call get_caller_context after confirmation)."
    )


def build_session_config(
    settings: Settings,
    tools: list[ToolSpec],
    extra_greeting: str = "",
    prompt_dir: Path = PROMPT_DIR,
    context: CallContext | None = None,
) -> SessionConfig:
    """Raise KeyError or ValueError if a prompt has a placeholder we cannot fill.

    Without a context the v1 prompts are used, which offer property search only.
    """
    values: dict[str, str] = {
        "agent_name": settings.agent_name,
        "org_name": settings.org_name,
        "recorded_clause": ", and that this call is recorded" if settings.record_calls else "",
    }
    version = "v1"
    if context:
        version = "v2"
        cities = ", ".join(context.available_cities) if context.available_cities else "check search"
        if context.outbound:
            # Private caller details are withheld from initial outbound prompts until the caller
            # confirms and the model calls get_caller_context(caller_confirmed=True).
            known_text = (
                "withheld until caller confirms (call get_caller_context after confirmation)"
            )
            prior_context = ""
        else:
            known_text = (
                json.dumps(spoken_known(context.known), ensure_ascii=False)
                if context.known
                else "nothing"
            )
            prior_context = _inbound_extra_context(context)
        values = {
            "agent_name": context.agent_name,
            "org_name": context.org_name,
            "now": f"{context.now:%A} {context.now.day} {context.now:%B %Y, %H:%M}",
            "known": known_text,
            "prior_context": prior_context,
            "available_cities": cities,
            "recorded_clause": (
                ", and that this call is recorded" if settings.record_calls else ""
            ),
        }

    values |= _COVERED if settings.wait_sounds and clips_fit(settings) else _NOT_COVERED

    def load(name: str) -> str:
        text = (prompt_dir / f"{name}_{version}.md").read_text(encoding="utf-8")
        return Template(text).substitute(values).strip()

    def load_optional(name: str) -> str:
        path = prompt_dir / f"{name}_{version}.md"
        if not path.is_file():
            return ""
        return Template(path.read_text(encoding="utf-8")).substitute(values).strip()

    live = load("live")
    backend = load("backend")
    single = load_optional("single")
    if context and context.outbound and context.purpose is not None:
        values["who"] = _who(context.known.get("name"))
        greeting = load("greeting_followup")
        addon = load("followup")
        live = f"{live}\n\n{addon}"
        if single:
            single = f"{single}\n\n{addon}"
    elif context and context.outbound:
        greeting = load("greeting_outbound")
        addon = load("outbound")
        live = f"{live}\n\n{addon}"
        if single:
            single = f"{single}\n\n{addon}"
    else:
        greeting = load("greeting")

    if extra_greeting:
        already_has_recording = (
            "recorded" in extra_greeting.lower() and "recorded" in greeting.lower()
        )
        if not already_has_recording:
            greeting = f"{greeting} {extra_greeting}"

    return SessionConfig(
        live_instructions=live,
        backend_instructions=backend,
        greeting_instruction=greeting,
        tools=list(tools),
        single_model_instructions=single,
    )
