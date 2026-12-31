"""Throwaway databases, all named nira_bench_*. The development database is never touched."""

import json
import re
from urllib.parse import urlsplit, urlunsplit

import asyncpg

PREFIX = "nira_bench_"
NAME = re.compile(r"nira_bench_[a-z0-9_]{1,50}")


def with_database(url: str, name: str) -> str:
    return urlunsplit(urlsplit(url)._replace(path=f"/{name}"))


def _plain(url: str) -> str:
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _checked(name: str) -> str:
    if not NAME.fullmatch(name):
        raise ValueError(f"refusing to touch a database not named {PREFIX}*")
    return name


class Databases:
    def __init__(self, owner_url: str) -> None:
        self._owner_url = owner_url
        self.made: set[str] = set()

    async def _admin(self, statement: str) -> None:
        connection = await asyncpg.connect(_plain(with_database(self._owner_url, "postgres")))
        try:
            await connection.execute(statement)
        finally:
            await connection.close()

    async def create(self, name: str, template: str | None = None) -> None:
        source = f' TEMPLATE "{_checked(template)}"' if template else ""
        self.made.add(_checked(name))
        await self._admin(f'CREATE DATABASE "{name}"{source}')

    async def drop_all(self) -> None:
        for name in sorted(self.made):
            try:
                await self._admin(f'DROP DATABASE IF EXISTS "{_checked(name)}" WITH (FORCE)')
                self.made.discard(name)
            except (OSError, asyncpg.PostgresError) as error:
                print(f"could not drop {name} ({type(error).__name__}); drop it by hand")

    async def outcome(self, name: str, call_sid: str) -> dict | None:
        """The stored record of one call, or None while it is missing or unfinished."""
        connection = await asyncpg.connect(_plain(with_database(self._owner_url, _checked(name))))
        try:
            call = await connection.fetchrow(
                "SELECT id, status, end_reason, metrics, usage FROM calls"
                " WHERE provider_call_id = $1",
                call_sid,
            )
            if call is None or call["status"] == "in_progress":
                return None
            turns = await connection.fetch(
                "SELECT speaker, text, start_ms FROM transcript_turns WHERE call_id = $1"
                " ORDER BY seq",
                call["id"],
            )
            tools = await connection.fetch(
                "SELECT name, arguments, result FROM tool_invocations WHERE call_id = $1"
                " ORDER BY created_at",
                call["id"],
            )
        finally:
            await connection.close()
        metrics = json.loads(call["metrics"] or "null")
        usage = json.loads(call["usage"] or "null")
        used = [
            {
                "name": t["name"],
                "arguments": json.loads(t["arguments"]),
                "result": json.loads(t["result"]),
            }
            for t in tools
        ]
        return {
            "status": call["status"],
            "end_reason": call["end_reason"],
            "transcript": [dict(t) for t in turns],
            "tools": used,
            "booked": any(
                c["name"] == "book_visit" and c["result"].get("booked") is True for c in used
            ),
            "errors": (metrics or {}).get("errors", []),
            "gateway_metrics": metrics,
            "usage": usage,
            "input_tokens": input_tokens(usage),
        }


def input_tokens(usage: object) -> int | None:
    """Input tokens wherever a vendor's usage record keeps them; None if it has none."""
    if not isinstance(usage, dict):
        return None
    for key in ("input_tokens", "promptTokenCount", "prompt_tokens", "input_token_count"):
        if isinstance(usage.get(key), int):
            return usage[key]
    found = [n for value in usage.values() if (n := input_tokens(value)) is not None]
    return sum(found) if found else None
