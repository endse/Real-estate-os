"""Builds the voice session instructions from the prompt files."""

from pathlib import Path
from string import Template

from app.settings import Settings
from app.voice.providers.base import SessionConfig, ToolSpec

PROMPT_DIR = Path(__file__).parent / "prompts"


def build_session_config(
    settings: Settings,
    tools: list[ToolSpec],
    extra_greeting: str = "",
    prompt_dir: Path = PROMPT_DIR,
) -> SessionConfig:
    """Raise KeyError or ValueError if a prompt has a placeholder we cannot fill."""
    values = {"agent_name": settings.agent_name, "org_name": settings.org_name}

    def load(name: str) -> str:
        text = (prompt_dir / name).read_text(encoding="utf-8")
        return Template(text).substitute(values).strip()

    greeting = load("greeting_v1.md")
    if extra_greeting:
        greeting = f"{greeting} {extra_greeting}"
    return SessionConfig(
        live_instructions=load("live_v1.md"),
        backend_instructions=load("backend_v1.md"),
        greeting_instruction=greeting,
        tools=list(tools),
    )
