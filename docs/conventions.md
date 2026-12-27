# Conventions

Plan: `docs/phase-1-plan.md`. Vendor wire formats: `docs/voice-protocols.md`. Full spec: `docs/spec-v1.1.docx`.

## Stack
- Backend: Python 3.13, uv, FastAPI, in `services/backend` (one package, `app`). Web (from M3): Next.js in `apps/web`.
- Lint and format: ruff, line length 100. Type hints on all public functions.

## Commands (run from `services/backend`)
| Task | Command |
|---|---|
| Install | `uv sync` |
| Tests | `uv run pytest -q` |
| Lint | `uv run ruff check . && uv run ruff format --check .` |
| Voice gateway | `uv run uvicorn app.gateway:app --port 8080` |

## Rules
- Audio inside the app is always PCM16 little-endian mono 8 kHz in 20 ms frames (320 bytes). Convert only inside a provider adapter.
- Vendor field names and event types stay inside `voice/exotel.py` and `voice/providers/*`. Everything else uses `voice/providers/base.py`.
- Nothing may block the event loop in the audio path. Slow work goes in a task.
- Model output, tool arguments and caller speech are untrusted. Validate tool arguments with pydantic. The backend decides facts; the model never does.
- Never log secrets, full phone numbers (keep the last 4 digits) or audio payloads. URLs that contain a key must not reach logs or exception text.
- Settings come from environment variables through `app/settings.py`. Every new one goes in `.env.example`.
- Time-dependent code takes an injectable clock, so tests do not sleep for real durations.
- Tests never call real vendors. Use fakes that follow `docs/voice-protocols.md`.
