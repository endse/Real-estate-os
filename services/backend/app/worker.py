"""Background work: uv run python -m app.worker.

Writes the summary of each finished call, closes calls whose gateway was lost, and places
callbacks: for enquiries and for follow-ups given to the AI. With OUTBOUND_MODE off it places none,
and hands each due AI follow-up back to a person.
The queues are tables. No transaction is open while the model or the phone company is working.
"""

import asyncio
import logging
import wave
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import httpx

from app.db import Database
from app.domain import callbacks, calls, summaries
from app.settings import Settings, get_settings
from app.summaries.client import OpenAISummarizer, Summarizer, SummaryError
from app.summaries.evidence import verify
from app.voice.dialler import DevDialler, Dialler, DialResult, ExotelDialler, config_problem

logger = logging.getLogger(__name__)

CONCURRENCY = 2
IDLE_S = 2.0
MAX_ATTEMPTS = 5
BACKOFF_S = (5, 20, 60, 180)  # after the first, second, third and fourth failure
# The lease outlasts the longest a job may run, so a live worker is not overtaken.
VENDOR_LIMIT_S = 60.0
LEASE_S = 120
MAX_OUTAGE_WAIT_S = 30.0
CALLBACK_IDLE_S = 2.0
CALLBACK_LEASE_S = 60
CALL_CHECK_S = 15
LOST_CHECK_S = 60.0
# How long after the longest possible call one still in progress has lost its gateway.
LOST_GRACE = timedelta(minutes=5)


class Worker:
    def __init__(
        self,
        database: Database,
        summarizer: Summarizer,
        *,
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._db = database
        self._summarizer = summarizer
        self._wait = wait

    async def run(self) -> None:
        """Until cancelled."""
        async with asyncio.TaskGroup() as group:
            for _ in range(CONCURRENCY):
                group.create_task(self._loop())

    async def _loop(self) -> None:
        outage = 0.0
        while True:
            try:
                worked = await self.run_once()
            except Exception as error:
                # The type only: database errors quote the values of the failed statement.
                outage = min(outage * 2 or 1.0, MAX_OUTAGE_WAIT_S)
                logger.error("summary worker: %s, waiting %.0f s", type(error).__name__, outage)
                await self._wait(outage)
                continue
            outage = 0.0
            if not worked:
                await self._wait(IDLE_S)

    async def run_once(self) -> bool:
        """Claims and finishes at most one job. False if none was due."""
        async with self._db.anonymous() as connection:
            job = await summaries.claim(connection, LEASE_S, MAX_ATTEMPTS)
        if job is None:
            return False
        org_id, call_id, attempts = job
        try:
            await self._summarise(org_id, call_id, attempts)
        except asyncio.CancelledError:
            async with self._db.tenant(org_id) as connection:
                await summaries.release(connection, org_id, call_id, attempts)
            raise
        except SummaryError as error:
            await self._failed(org_id, call_id, attempts, error.code, error.retryable)
        except Exception as error:
            logger.error("call %s: %s", call_id, type(error).__name__)
            await self._failed(org_id, call_id, attempts, "internal", True)
        return True

    async def _summarise(self, org_id: UUID, call_id: UUID, attempts: int) -> None:
        async with self._db.tenant(org_id) as connection:
            turns = (await calls.get_call(connection, org_id, call_id)).transcript
            recorded = await summaries.recorded(connection, org_id, call_id)
        try:
            async with asyncio.timeout(VENDOR_LIMIT_S):
                answer = await self._summarizer.summarize(turns, recorded)
        except TimeoutError:
            raise SummaryError("timeout", retryable=True) from None
        checked = verify(answer, turns)
        async with self._db.tenant(org_id) as connection:
            saved = await summaries.save(
                connection,
                org_id,
                call_id,
                attempts,
                model=self._summarizer.model,
                **vars(checked),
            )
        logger.info("call %s: %s", call_id, "summarised" if saved else "no longer ours")

    async def _failed(
        self, org_id: UUID, call_id: UUID, attempts: int, code: str, retryable: bool
    ) -> None:
        retry_in = BACKOFF_S[attempts - 1] if retryable and attempts < MAX_ATTEMPTS else None
        logger.warning(
            "call %s: attempt %d failed (%s)%s",
            call_id,
            attempts,
            code,
            "" if retry_in is None else f", retrying in {retry_in} s",
        )
        async with self._db.tenant(org_id) as connection:
            await summaries.fail(connection, org_id, call_id, attempts, code, retry_in)


class CallbackWorker:
    def __init__(
        self,
        database: Database,
        dialler: Dialler,
        config: callbacks.CallbackConfig,
        max_call_seconds: int,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._db = database
        self._dialler = dialler
        self._config = config
        self._max_call = timedelta(seconds=max_call_seconds)
        self._now = now
        self._wait = wait

    async def run(self) -> None:
        """Until cancelled."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._loop("follow-up queueing", self.queue_once))
            if self._config.mode == "off":
                return  # nothing is dialled, and the phone company is never asked anything
            group.create_task(self._loop("callback dialling", self.dial_once))
            group.create_task(self._loop("callback checking", self.check_once))

    async def _loop(self, name: str, step: Callable[[], Awaitable[bool]]) -> None:
        outage = 0.0
        while True:
            try:
                worked = await step()
            except Exception as error:
                # The type only: database errors quote the values of the failed statement.
                outage = min(outage * 2 or 1.0, MAX_OUTAGE_WAIT_S)
                logger.error("%s: %s, waiting %.0f s", name, type(error).__name__, outage)
                await self._wait(outage)
                continue
            outage = 0.0
            if not worked:
                await self._wait(CALLBACK_IDLE_S)

    async def queue_once(self) -> bool:
        """Takes at most one due AI follow-up: a callback, or back to a person if calls are off.
        False if none was due."""
        off = self._config.mode == "off"
        async with self._db.anonymous() as connection:
            job = await callbacks.claim_followup(
                connection, self._now(), CALLBACK_LEASE_S, calls_off=off
            )
        if job is None:
            return False
        org_id, followup_id = job
        async with self._db.tenant(org_id) as connection:
            await callbacks.queue_followup(
                connection, org_id, followup_id, self._now(), calls_off=off
            )
        return True

    async def dial_once(self) -> bool:
        """Takes at most one due callback. False if none was due."""
        async with self._db.anonymous() as connection:
            job = await callbacks.claim(connection, self._now(), CALLBACK_LEASE_S)
        if job is None:
            return False
        org_id, callback_id = job
        async with self._db.tenant(org_id) as connection:
            dial = await callbacks.start_attempt(
                connection, org_id, callback_id, self._config, self._now()
            )
        if dial is None:
            return True
        # The attempt is committed. If we die from here on it is never dialled again.
        try:
            result = await self._dialler.place(dial.phone, dial.caller_id, dial.token)
        except Exception as error:
            logger.error("attempt %s: %s", dial.attempt_id, type(error).__name__)
            result = DialResult("unknown")
        async with self._db.tenant(org_id) as connection:
            await callbacks.record_dial(
                connection,
                org_id,
                dial.attempt_id,
                result.outcome,
                result.provider_call_id,
                self._now(),
            )
        logger.info("attempt %s: %s", dial.attempt_id, result.outcome)
        return True

    async def check_once(self) -> bool:
        """Looks at no more than one open attempt. False if none was due."""
        async with self._db.anonymous() as connection:
            job = await callbacks.claim_open_attempt(connection, self._now(), CALL_CHECK_S)
        if job is None:
            return False
        org_id, attempt_id = job
        async with self._db.tenant(org_id) as connection:
            sid = await callbacks.provider_call_to_check(connection, org_id, attempt_id)
        status = await self._dialler.status(sid) if sid else None
        async with self._db.tenant(org_id) as connection:
            await callbacks.settle(
                connection, org_id, attempt_id, status, self._now(), self._max_call
            )
        return True


def _readable_recording(data_dir: str, relative: str) -> str | None:
    """`relative` if that recording is on disk and whole.

    The gateway holds the audio in memory and writes the file as a call ends, so there is one only
    if it got that far, for example when the database could not be reached. A half-written file
    is left unnamed.
    """
    path = Path(data_dir) / relative
    try:
        with wave.open(str(path), "rb") as audio:
            size = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
        return relative if 0 < size <= path.stat().st_size - 44 else None
    except (OSError, EOFError, wave.Error):
        return None


class LostCalls:
    """Closes calls left in progress by a gateway that stopped. Needs no OUTBOUND_MODE."""

    def __init__(
        self,
        database: Database,
        max_call_seconds: int,
        data_dir: str,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._db = database
        self._max_call = timedelta(seconds=max_call_seconds)
        self._data_dir = data_dir
        self._now = now
        self._wait = wait

    async def run(self) -> None:
        """Until cancelled."""
        outage = 0.0
        while True:
            try:
                await self.run_once()
            except Exception as error:
                outage = min(outage * 2 or 1.0, MAX_OUTAGE_WAIT_S)
                logger.error("lost calls: %s, waiting %.0f s", type(error).__name__, outage)
                await self._wait(outage)
                continue
            outage = 0.0
            await self._wait(LOST_CHECK_S)

    async def run_once(self) -> int:
        """How many calls it closed. One that fails is tried again next time."""
        now = self._now()
        async with self._db.anonymous() as connection:
            lost = await calls.find_lost(connection, now - self._max_call - LOST_GRACE)
        closed = 0
        for org_id, call_id in lost:
            try:
                recording = await asyncio.to_thread(
                    _readable_recording, self._data_dir, f"recordings/{org_id}/{call_id}.wav"
                )
                async with self._db.tenant(org_id) as connection:
                    done = await calls.close_lost(
                        connection, org_id, call_id, now, self._max_call, recording
                    )
                if done:
                    closed += 1
                    logger.warning("call %s: closed as lost", call_id)
            except Exception as error:
                logger.error("call %s: could not close (%s)", call_id, type(error).__name__)
        return closed


def _required(settings: Settings) -> tuple[str, str]:
    """(database URL, API key), or exits saying which is missing."""
    values = []
    for name, value in (
        ("DATABASE_URL", settings.database_url),
        ("OPENAI_API_KEY", settings.openai_api_key),
    ):
        if value is None or not value.get_secret_value():
            raise SystemExit(f"{name} is not set. The summary worker cannot start without it.")
        values.append(value.get_secret_value())
    return values[0], values[1]


async def _serve(settings: Settings, url: str, key: str) -> None:
    database = Database(url)
    try:
        async with httpx.AsyncClient() as http:
            logger.info("summary worker started, model %s", settings.summary_model)
            summariser = OpenAISummarizer(http, key, settings.summary_model)
            async with asyncio.TaskGroup() as group:
                group.create_task(Worker(database, summariser).run())
                lost = LostCalls(database, settings.max_call_seconds, settings.data_dir)
                group.create_task(lost.run())
                group.create_task(_callback_worker(settings, database, http).run())
    finally:
        await database.dispose()


def _callback_worker(
    settings: Settings, database: Database, http: httpx.AsyncClient
) -> CallbackWorker:
    real = settings.outbound_mode in ("test", "live")
    dialler = ExotelDialler(http, settings) if real else DevDialler()
    config = callbacks.CallbackConfig(settings.outbound_mode, settings.test_numbers)
    logger.info("callback worker started, mode %s", settings.outbound_mode)
    return CallbackWorker(database, dialler, config, settings.max_call_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    url, key = _required(settings)
    if settings.outbound_mode in ("test", "live") and (problem := config_problem(settings)):
        raise SystemExit(f"{problem} Callbacks cannot start without it.")
    try:
        # Ctrl+C cancels the task, on Windows too.
        asyncio.run(_serve(settings, url, key))
    except KeyboardInterrupt:
        logger.info("summary worker stopped")


if __name__ == "__main__":
    main()
