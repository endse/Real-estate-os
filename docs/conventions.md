# Conventions

Plan: `docs/phase-1-plan.md`. Vendor wire formats: `docs/voice-protocols.md`. Full spec: `docs/spec-v1.1.docx`.

## Stack
- Backend: Python 3.13, uv, FastAPI, in `services/backend` (one package, `app`). Web (from M3): Next.js in `apps/web`.
- Lint and format: ruff, line length 100. Type hints on all public functions.

## Commands (run from `services/backend`)
| Task | Command |
|---|---|
| Start everything (from the repo root) | `powershell -ExecutionPolicy Bypass -File scripts\start.ps1` (`-DryRun` only checks, `-Build` rebuilds the web app) |
| Install | `uv sync` |
| Database | `docker compose up -d --wait postgres` (from the repo root; port 5433) |
| Migrate | `uv run alembic upgrade head` |
| Tests | `uv run pytest -q` |
| Lint | `uv run ruff check . && uv run ruff format --check .` |
| Voice gateway | `uv run uvicorn app.gateway:app --port 8090` |
| CRM API | `uv run uvicorn app.api.main:app --port 8100` |
| Worker (summaries, lost calls, callbacks) | `uv run python -m app.worker` |
| Allow callbacks | `uv run python -m app.cli record-approval --help` (see `docs/callbacks.md`) |
| New demo company, with logins for a reviewer | `uv run python -m app.cli prepare-demo` (see `docs/demo-pack.md`) |
| Compare two versions of the voice agent | `uv run python ../../evals/bench/run.py` (real Gemini calls, costs money; see `evals/bench/README.md`) |
| Record the agent's own wait sounds again | `uv run python -m app.voice.make_sounds` (after changing the voice) |
| Demo listings | `uv run python -m app.cli add-demo-properties --org SLUG` (`--unpublish` hides them) |
| Hosting image (from the repo root) | `docker build -f deploy/Dockerfile -t realestate-os:local .` (see `docs/hosting.md`) |
| Web app (from `apps/web`) | `pnpm install`, `pnpm dev` (port 3100, forwards `/api` to 8100), `pnpm check` (lint, types, build), `pnpm e2e` |
| Check the web app while it is being served | `NEXT_DIST_DIR=.next-check pnpm check`. Plain `pnpm check` replaces the build in `.next`; the e2e tests use `.next-e2e` |

## Rules
- Audio inside the app is always PCM16 little-endian mono 8 kHz in 20 ms frames (320 bytes). Convert only inside a provider adapter.
- Vendor field names and event types stay inside `voice/exotel.py` and `voice/providers/*`. Everything else uses `voice/providers/base.py`.
- Nothing may block the event loop in the audio path. Slow work goes in a task.
- Model output, tool arguments and caller speech are untrusted. Validate tool arguments with pydantic. The backend decides facts; the model never does.
- Never log secrets, full phone numbers (keep the last 4 digits) or audio payloads. URLs that contain a key must not reach logs or exception text.
- Settings come from environment variables through `app/settings.py`. Every new one goes in `.env.example`.
- Time-dependent code takes an injectable clock, so tests do not sleep for real durations.
- Tests never call real vendors. Use fakes that follow `docs/voice-protocols.md`.
- Callbacks and AI follow-up calls: read `docs/callbacks.md` and `docs/ai-followups.md` first. The gateway, API and worker must run with the same `OUTBOUND_MODE`.

## Database
- Schema: `migrations/versions/*.sql`. Never edit a migration that has been committed; add a new one.
- SQL is written by hand with `sqlalchemy.text` and bound parameters. No ORM. Never build SQL from input.
- All tenant data is reached through `Database.tenant(org_id)`: one transaction, limited by row-level security. `org_id` comes from the login or the dialled number, never from a request body, model output or a tool argument.
- Business rules live in `app/domain/*`: functions that take an open connection and `org_id`, never commit, and raise `DomainError` with a message safe to show. API routes and voice tools only translate to and from them.
- Lead changes add an `activities` row; logins, user changes and imports add an `audit_logs` row. Use the helpers in `app/domain/common.py`.
- Phone numbers are stored as E.164. Money is whole rupees in `bigint`. Times are `timestamptz`, shown in the organisation's timezone.
- Database tests use the `db`, `owner` and `make_org` fixtures in `tests/conftest.py` and always create their own organisation.
