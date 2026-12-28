"""Builds the voice session instructions from the prompt files."""

import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from string import Template
from typing import Any

from app.settings import Settings
from app.voice.providers.base import SessionConfig, ToolSpec

PROMPT_DIR = Path(__file__).parent / "prompts"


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
    """For a follow-up callback, their upcoming booked visits: property, time, reference."""


def _who(name: object) -> str:
    """The question that opens a follow-up call. Only letters of the first name are used: the
    name may have come from a caller, and this goes into an instruction."""
    words = str(name or "").split()
    first = "".join(c for c in words[0] if unicodedata.category(c)[0] in "LM") if words else ""
    if first:
        return f'whether you are speaking to the person named "{first[:30]}"'
    return "whether you are speaking to the person who asked or agreed to get this call"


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
    values = {"agent_name": settings.agent_name, "org_name": settings.org_name}
    version = "v1"
    if context:
        version = "v2"
        values = {
            "agent_name": context.agent_name,
            "org_name": context.org_name,
            "now": f"{context.now:%A} {context.now.day} {context.now:%B %Y, %H:%M}",
            "known": json.dumps(context.known, ensure_ascii=False) if context.known else "nothing",
        }

    def load(name: str) -> str:
        text = (prompt_dir / f"{name}_{version}.md").read_text(encoding="utf-8")
        return Template(text).substitute(values).strip()

    live = load("live")
    if context and context.outbound and context.purpose is not None:
        values["call_data"] = json.dumps(
            {"reason_for_call": context.purpose, "booked_visits": context.visits},
            ensure_ascii=False,
        )
        values["who"] = _who(context.known.get("name"))
        greeting = load("greeting_followup")
        live = f"{live}\n\n{load('followup')}"
    elif context and context.outbound:
        greeting = load("greeting_outbound")
        live = f"{live}\n\n{load('outbound')}"
    else:
        greeting = load("greeting")
    if extra_greeting:
        greeting = f"{greeting} {extra_greeting}"
    return SessionConfig(
        live_instructions=live,
        backend_instructions=load("backend"),
        greeting_instruction=greeting,
        tools=list(tools),
    )
