"""Database engine and a LISTEN helper."""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable

import asyncpg
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from backend.core.config import Settings

log = logging.getLogger(__name__)

# The database cancelled the transaction: deadlock, or serialization failure. Nothing was stored, so
# the whole transaction can be run again.
RETRY_SQLSTATES = frozenset({"40P01", "40001"})


def sqlstate(exc: BaseException | None) -> str | None:
    """The SQLSTATE of a database error, found through SQLAlchemy's wrapper and the driver's own
    exception (`orig`, `__cause__`, `__context__`). None for anything else."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        for attr in ("sqlstate", "pgcode"):
            value = getattr(exc, attr, None)
            if isinstance(value, str) and len(value) == 5:
                return value
        exc = getattr(exc, "orig", None) or exc.__cause__ or exc.__context__
    return None


def is_retryable(exc: BaseException) -> bool:
    return sqlstate(exc) in RETRY_SQLSTATES


async def run_transaction[T](
    engine: AsyncEngine,
    work: Callable[[AsyncConnection], Awaitable[T]],
    *,
    tries: int = 3,
) -> T:
    """Run `work(conn)` in one transaction; if the database cancels it (deadlock 40P01, serialization
    failure 40001), roll back and run it again after a short random pause, at most `tries` times.

    `work` is called anew for each try, so it must build all its state inside (sets, lists, results)
    and do nothing outside the transaction: no files, no messages. Everything it stored, audited or
    published through `conn` is rolled back with the failed try. Other errors pass through at once.
    """
    for attempt in range(1, tries + 1):
        try:
            async with engine.begin() as conn:
                return await work(conn)
        except Exception as exc:
            if attempt >= tries or not is_retryable(exc):
                raise
            log.warning(
                "transaction cancelled (SQLSTATE %s); try %d of %d", sqlstate(exc), attempt + 1, tries
            )
            await asyncio.sleep(random.uniform(0.02, 0.12) * attempt)
    raise AssertionError("unreachable")  # pragma: no cover


def asyncpg_dsn(database_url: str) -> str:
    """The URL in the form the raw driver wants: `postgresql://...`."""
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)


def make_engine(settings: Settings) -> AsyncEngine:
    url = make_url(settings.database_url).set(drivername="postgresql+asyncpg")
    return create_async_engine(
        url,
        pool_size=5,
        max_overflow=3,
        pool_pre_ping=True,
        pool_recycle=1800,
        hide_parameters=True,  # errors must not carry tokens, passwords or file names
        connect_args={
            "server_settings": {"application_name": "mm-core", "timezone": "UTC", "jit": "off"}
        },
    )


async def listen(
    database_url: str,
    handlers: dict[str, Callable[[str], None]],
    stop: asyncio.Event,
    ready: asyncio.Event | None = None,
) -> None:
    """Call `handlers[channel](payload)` for each NOTIFY until `stop` is set.

    `ready` (optional) is set once every channel is listened to; a NOTIFY sent before that is lost.

    Reconnects with a growing delay. Callers must also poll, because notifications sent while the
    connection was down are lost.
    """
    delay = 1.0
    while not stop.is_set():
        conn = None
        try:
            conn = await asyncpg.connect(asyncpg_dsn(database_url), timeout=10)
            for channel, handler in handlers.items():
                await conn.add_listener(
                    channel, lambda _c, _pid, _ch, payload, h=handler: h(payload)
                )
            delay = 1.0
            if ready is not None:
                ready.set()
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=30)
                except TimeoutError:
                    await conn.execute("SELECT 1")  # notices a dead connection
        except (OSError, asyncpg.PostgresError, TimeoutError) as exc:
            log.warning("LISTEN connection lost (%s); retrying in %.0fs", type(exc).__name__, delay)
            try:
                await asyncio.wait_for(stop.wait(), timeout=delay)
            except TimeoutError:
                pass
            delay = min(delay * 2, 30.0)
        finally:
            if conn is not None and not conn.is_closed():
                try:
                    await asyncio.wait_for(conn.close(), timeout=5)
                except (OSError, asyncpg.PostgresError, TimeoutError):
                    conn.terminate()
