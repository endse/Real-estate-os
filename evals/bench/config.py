"""Paths, the developer's secrets and the arms to compare."""

import os
import re
import sys
from pathlib import Path

BENCH = Path(__file__).resolve().parent
ROOT = BENCH.parents[1]  # the checkout this file is in: WORKTREE means its current files
BACKEND = ROOT / "services" / "backend"
CACHE = BENCH / ".cache"
RESULTS = BENCH / "results"
PYTHON = BACKEND / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DEMO_LINE = "+918000000000"
DEMO_SLUG = "demo-realty"

AUDIO = BENCH / "audio"  # the caller's recorded lines, tracked in git
JUDGE_MODEL = "gemini-flash-latest"  # --judge-model gemini-pro-latest with a paid key
# Tried in this order, with the most requests to make of each in a day. The free tier allows 10.
TTS_MODELS = {
    "gemini-3.8-flash-lite-tts": 6,
    "gemini-3.1-flash-tts-preview": 10,
    "gemini-2.5-flash-preview-tts": 10,
}

# ref: a git ref, or WORKTREE for the current files. env: overrides of that version's render.yaml.
DEFAULT_ARMS: dict[str, dict] = {
    "before": {"ref": "3222030", "env": {}},
    # Off in render.yaml until it is measured there, but it is most of what is being compared.
    "after": {"ref": "WORKTREE", "env": {"TURN_DETECTOR": "smart_turn"}},
}

# Keys of render.yaml that describe the hosting, not the agent.
HOSTING_KEYS = {"PORT", "DATA_DIR", "CLIENT_IP_HEADER", "PUBLIC_URL", "COOKIE_SECURE"}

_secrets: set[str] = set()


def utf8() -> None:
    """Hindi output crashes a Windows console otherwise."""
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")


def keep_secret(*values: str) -> None:
    _secrets.update(v for v in values if v and len(v) >= 6)


def redact(text: str) -> str:
    """Hide every known secret. Use on anything from a subprocess or a library before showing."""
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, "***")
    text = re.sub(r"postgres(ql)?(\+\w+)?://\S+", "postgresql://***", text)
    return re.sub(r"(?i)([?&]key=)[^&\s\"']+", r"\1***", text)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.strip().partition("=")
        if separator and not name.startswith("#"):
            values[name.strip()] = value.strip().strip("\"'")
    return values


def load_secrets() -> dict[str, str]:
    """GEMINI_API_KEY and the two database URLs, from the environment or services/backend/.env."""
    found = read_env_file(BACKEND / ".env")
    wanted = ("GEMINI_API_KEY", "DATABASE_URL", "DATABASE_OWNER_URL")
    secrets = {name: os.environ.get(name) or found.get(name, "") for name in wanted}
    missing = [name for name, value in secrets.items() if not value]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} in services/backend/.env")
    keep_secret(*secrets.values())
    return secrets


def render_env(text: str) -> dict[str, str]:
    """The plain `key`/`value` pairs of a Render blueprint. Secrets there have no value."""
    pairs = re.findall(r"^\s*- key:\s*(\w+)\s*\n\s*value:\s*(.*?)\s*$", text, flags=re.MULTILINE)
    return {key: value.strip("\"'") for key, value in pairs if key not in HOSTING_KEYS}
