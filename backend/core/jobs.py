"""Job queue access. All queue rules live in the SQL functions of migration 0003."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.core.config import Settings

log = logging.getLogger(__name__)

# Job types that change files on the NAS. Not claimed while library_writable is false.
WRITE_JOB_TYPES = frozenset({"write_xmp", "move_files", "undo_file_batch"})


class LeaseLost(Exception):  # noqa: N818 - name fixed by backend/INTERFACES.md
    """Another runner owns the job now. The handler must stop and store nothing."""


class JobError(Exception):
    """A job failed. `message` may contain IDs but never file names."""

    def __init__(self, code: str, message: str, retry: bool = True) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retry = retry


@dataclass
class JobContext:
    job_id: int
    job_type: str
    asset_id: int | None
    payload: dict
    settings: Settings
    engine: AsyncEngine
    lease_token: uuid.UUID
    attempt: int = 1
    finished: bool = field(default=False, init=False)

    async def heartbeat(self, progress: dict | None = None) -> None:
        async with self.engine.begin() as conn:
            expires = (
                await conn.execute(
                    text("SELECT heartbeat_job(:id, :tok, CAST(:progress AS jsonb))"),
                    {
                        "id": self.job_id,
                        "tok": self.lease_token,
                        "progress": None if progress is None else _json(progress),
                    },
                )
            ).scalar_one()
        if expires is None:
            raise LeaseLost

    @asynccontextmanager
    async def finish(self) -> AsyncIterator[AsyncConnection]:
        """One transaction: marks the job done and yields the connection for storing results."""
        async with self.engine.begin() as conn:
            result = (
                await conn.execute(
                    text("SELECT finish_job(:id, :tok)"),
                    {"id": self.job_id, "tok": self.lease_token},
                )
            ).scalar_one()
            if result != "finished":
                raise LeaseLost
            yield conn
        self.finished = True

    @asynccontextmanager
    async def finish_last(self) -> AsyncIterator[AsyncConnection]:
        """Like `finish()`, but `finish_job` runs LAST, at the end of the transaction.

        Use it where the handler locks or updates rows that API decisions lock before they enqueue a
        job (faces, face_clusters, persons): the job row is then locked after those rows, as in the
        decision, so the two cannot wait for each other. Yields the connection for the work; when the
        block ends without error `finish_job` is called on the same connection. If the answer is not
        "finished" (lease lost, job already finished) `LeaseLost` is raised and the whole transaction,
        including everything the handler stored, is rolled back. An exception in the block also rolls
        back and the job is not finished. Same rule as `finish()`: use it exactly once, last.

        The job row is not locked while the work runs, so `heartbeat()` (and the runner's own) is never
        blocked by it. A decision that enqueues the same job meanwhile sets `rerun`, which `finish_job`
        sees under its row lock and requeues the job instead of marking it done.
        """
        async with self.engine.begin() as conn:
            yield conn
            result = (
                await conn.execute(
                    text("SELECT finish_job(:id, :tok)"),
                    {"id": self.job_id, "tok": self.lease_token},
                )
            ).scalar_one()
            if result != "finished":
                raise LeaseLost
        self.finished = True


Handler = Callable[[JobContext], Awaitable[None]]


def _json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


async def claim_jobs(engine: AsyncEngine, job_types: list[str], limit: int) -> list[dict]:
    """Lease up to `limit` jobs of one type for the NAS runner."""
    async with engine.begin() as conn:
        rows = await conn.execute(
            text("SELECT * FROM claim_jobs('nas', CAST(:types AS text[]), :limit, NULL)"),
            {"types": job_types, "limit": limit},
        )
        return [dict(r) for r in rows.mappings()]


async def keep_first(conn: AsyncConnection, rows: list, limit: int) -> list:
    """Guard for claim_jobs: it can lease more jobs than asked for (the SQL subquery may run more
    than once). Keeps the first `limit` rows and gives the others back at once. A release does not
    use up an attempt (fail_job with p_release subtracts the one claim_jobs added)."""
    if len(rows) <= limit:
        return rows
    log.warning("claim_jobs returned %d jobs for a limit of %d; giving %d back", len(rows), limit, len(rows) - limit)
    for extra in rows[limit:]:
        await conn.execute(
            text("SELECT fail_job(:id, :tok, 'released', '', true, true)"),
            {"id": extra["id"], "tok": extra["lease_token"]},
        )
    return rows[:limit]


async def limit_claim(engine: AsyncEngine, rows: list[dict], limit: int) -> list[dict]:
    if len(rows) <= limit:
        return rows
    async with engine.begin() as conn:
        return await keep_first(conn, rows, limit)


async def fail_job(
    engine: AsyncEngine,
    job_id: int,
    token: uuid.UUID,
    code: str,
    message: str,
    *,
    retry: bool = True,
    release: bool = False,
) -> str | None:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text("SELECT fail_job(:id, :tok, :code, :msg, :retry, :release)"),
                {
                    "id": job_id,
                    "tok": token,
                    "code": code,
                    "msg": message,
                    "retry": retry,
                    "release": release,
                },
            )
        ).scalar_one()


async def enqueue(
    conn: AsyncConnection,
    job_type: str,
    dedupe_key: str,
    asset_id: int | None = None,
    payload: dict | None = None,
    priority: int | None = None,
    created_by: int | None = None,
) -> int:
    """Call inside the transaction of the change that causes the job."""
    return (
        await conn.execute(
            text(
                "SELECT enqueue_job(:t, :k, :a, CAST(:p AS jsonb), :prio, :by)"
            ),
            {
                "t": job_type,
                "k": dedupe_key,
                "a": asset_id,
                "p": _json(payload or {}),
                "prio": priority,
                "by": created_by,
            },
        )
    ).scalar_one()


async def queue_group_suggestions(conn: AsyncConnection, created_by: int | None = None) -> int:
    """`suggest_groups` for all groups (migration 0014): one live job, 20 seconds after the first
    decision, so decisions made one after another share a run. Call in the decision's transaction."""
    return (
        await conn.execute(text("SELECT queue_group_suggestions(:u)"), {"u": created_by})
    ).scalar_one()
