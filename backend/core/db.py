"""Database engine and a LISTEN helper."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import asyncpg
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from backend.core.config import Settings

log = logging.getLogger(__name__)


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
) -> None:
    """Call `handlers[channel](payload)` for each NOTIFY until `stop` is set.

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
