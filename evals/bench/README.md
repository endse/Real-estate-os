# Nira benchmark

Rings the real gateway of two versions of the agent with the same simulated callers, on real
Gemini Live and a real Postgres, and compares what the caller hears. Neither version is imported:
each is copied to `.cache/`, started as a process and talked to over the Exotel websocket.

## Run it
Needs `services/backend/.env` (GEMINI_API_KEY, DATABASE_URL, DATABASE_OWNER_URL), the Postgres
container and `uv sync`. It costs money. From `services/backend`:

    uv run python ../../evals/bench/make_audio.py   # only after changing a caller line
    uv run python ../../evals/bench/run.py --repeats 3
    uv run python ../../evals/bench/run.py --repeats 1 --scenarios budget_pause,book_tomorrow
    uv run python ../../evals/bench/run.py --score-only ../../evals/bench/results/RUN
    uv run python ../../evals/bench/listen.py ../../evals/bench/results/RUN
    uv run pytest ../../evals/bench/tests -q

Arms are in `config.py` (`before` is commit 3222030, `after` the current files), or give
`--arms-file` a JSON file of `name -> {ref, env}`. Each arm runs with the settings in its own
`render.yaml`, plus `env`: `after` turns the detector on, which `render.yaml` leaves off. The report
lists the settings that differ and how often the detector ended a turn. `--arms before,before` compares a version with itself, which shows the noise.
Scenarios are in `scenarios.py`.

## Requests and quotas
The caller's lines are recorded once in `audio/` (tracked in git), so a run needs no TTS. A run
opens one Gemini Live session per call (`--parallel`, default 2). Judging takes one text request per
scenario and one audio request per scenario and repeat, with `--judge-model` (default
`gemini-flash-latest`). Answers are cached in `.cache/judge`, so `--score-only` is free for what was
already judged. When a daily limit is hit, the report says PARTIAL and what is missing; score the
folder again the next day.

## What it measures
- Reply delay at the caller's ear, also ignoring the gateway's own sound clips.
- Whether the agent talks into a mid-sentence pause, stops when interrupted and carries on through
  a soft "hmm". The longest silence after a caller turn.
- The longest silence on turns that need a search, as median and p95: a filler shortens the reply
  delay there, but not the wait for the answer. After such a turn the caller waits for 2.5 s of
  quiet before going on, otherwise 0.7 s.
- From the database: tools, bookings, errors, transcript, input tokens (if the version stores them).
- Text checks (male first-person forms, fillers, repeated openings, English cliches), an LLM judge
  of the transcript against the tool results, and a blind A/B judge of the audio. Which version is
  played first alternates between repeats, so use two or more repeats.

`results/RUN/` holds `report.md`, `summary.json`, and in `calls/` one JSON and one stereo WAV
(caller left, agent right) per call. Calls that failed for infrastructure reasons are retried once
and listed in the report.

## Limits
- A synthetic caller and an LLM judge stand in for real phones and native listeners. There is no
  phone network, echo or background noise, and the delay leaves all of those out.
- The caller's lines are fixed, so they can fit a reply badly, mostly in the booking scenarios.
- Vendor load varies; arms alternate in time so that it affects both alike.
- The data is seeded by the first arm's code; later arms then apply their own migrations.
- Calls of one arm and repeat share a database, so a booking is visible to later calls of it.
- A hard kill (not Ctrl-C) can leave `nira_bench_*` databases or a gateway behind.
