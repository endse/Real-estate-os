"""Writes the summary of each finished call: uv run python -m app.worker.

The queue is the call_summaries table. No transaction is open while the model is working.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

import httpx

from app.db import Database
from app.domain import calls, summaries
from app.settings import Settings, get_settings
from app.summaries.client import OpenAISummarizer, Summarizer, SummaryError
from app.summaries.evidence import verify

logger = logging.getLogger(__name__)

CONCURRENCY = 2
IDLE_S = 2.0
MAX_ATTEMPTS = 5
BACKOFF_S = (5, 20, 60, 180)  # after the first, second, third and fourth failure
# The lease outlasts the longest a job may run, so a live worker is not overtaken.
VENDOR_LIMIT_S = 60.0
LEASE_S = 120
MAX_OUTAGE_WAIT_S = 30.0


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
        try:
            async with asyncio.timeout(VENDOR_LIMIT_S):
                answer = await self._summarizer.summarize(turns)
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
            await Worker(database, OpenAISummarizer(http, key, settings.summary_model)).run()
    finally:
        await database.dispose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = get_settings()
    url, key = _required(settings)
    try:
        # Ctrl+C cancels the task, on Windows too.
        asyncio.run(_serve(settings, url, key))
    except KeyboardInterrupt:
        logger.info("summary worker stopped")


if __name__ == "__main__":
    main()
