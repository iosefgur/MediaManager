"""Live events: publishing (pg_notify in the changing transaction) and dispatch to WebSockets.

Notification payload on channel `mm_events`: an `Event` (type, at, data), optionally with
`audience: {"users": [ids], "admin": bool}`. No audience means everybody. The audience is removed
before a client sees it. `job.changed` and `question.changed` travel as `{type, id}` only (the
8,000 byte limit of NOTIFY); the hub loads the rest.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from backend.core.serialize import JOB_COLUMNS, iso, job_dict

log = logging.getLogger(__name__)

CHANNEL = "mm_events"
ID_ONLY = ("job.changed", "question.changed")
MAX_QUEUE = 500
CLOSE = ""  # queue marker: the server is stopping, close the socket with 1001
_MAX_PAYLOAD = 7500


def _now() -> str:
    return iso(datetime.now(UTC)) or ""


async def publish(
    conn: AsyncConnection,
    event_type: str,
    data: dict,
    *,
    to_users: list[int] | None = None,
    to_admin: bool = False,
) -> None:
    """Send an event when the transaction of `conn` commits. Without recipients: everybody."""
    body: dict = {"type": event_type, "at": _now()}
    if event_type in ID_ONLY:
        body["id"] = data["id"]
    else:
        body["data"] = data
    if to_users is not None or to_admin:
        body["audience"] = {"users": list(to_users or []), "admin": to_admin}
    payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    if len(payload.encode()) > _MAX_PAYLOAD:
        raise ValueError(f"event {event_type} is too large for NOTIFY")
    await conn.execute(text("SELECT pg_notify(:c, :p)"), {"c": CHANNEL, "p": payload})


MAX_LISTED_ASSETS = 200  # docs/events.md: a change to more photos sends `resync` instead


async def publish_asset_changes(
    conn: AsyncConnection, asset_ids: Iterable[int], aspects: list[str]
) -> None:
    """`asset.changed` for up to 200 photos, otherwise one `resync` (docs/events.md)."""
    ids = list(dict.fromkeys(asset_ids))
    if not ids:
        return
    if len(ids) > MAX_LISTED_ASSETS:
        await publish(conn, "resync", {"reason": "bulk_change"})
    else:
        await publish(conn, "asset.changed", {"asset_ids": ids, "aspects": aspects})


@dataclass(eq=False)
class Subscriber:
    user_id: int
    is_admin: bool
    queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(MAX_QUEUE))

    def push(self, message: str) -> None:
        if self.queue.full():  # too slow: drop everything and tell the client to fetch again
            while not self.queue.empty():
                self.queue.get_nowait()
            message = json.dumps(
                {"type": "resync", "at": _now(), "data": {"reason": "events_lost"}}
            )
        self.queue.put_nowait(message)


Loader = Callable[[AsyncEngine, int], Awaitable[tuple[dict, dict | None] | None]]


async def _load_job(engine: AsyncEngine, job_id: int) -> tuple[dict, dict | None] | None:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(f"SELECT {JOB_COLUMNS}, created_by FROM jobs WHERE id = :id"), {"id": job_id}
            )
        ).mappings().first()
    if row is None:
        return None
    owner = [row["created_by"]] if row["created_by"] is not None else []
    return job_dict(row), {"users": owner, "admin": True}


class Hub:
    """Receives notifications (from `on_notify`) and sends them, in order, to subscribers."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._subscribers: set[Subscriber] = set()
        self._inbox: asyncio.Queue[str] = asyncio.Queue(10_000)
        self._loaders: dict[str, Loader] = {"job.changed": _load_job}

    def add_loader(self, event_type: str, loader: Loader) -> None:
        self._loaders[event_type] = loader

    def subscribe(self, user_id: int, is_admin: bool) -> Subscriber:
        sub = Subscriber(user_id, is_admin)
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        self._subscribers.discard(sub)

    def close_all(self) -> None:
        for sub in list(self._subscribers):
            sub.push(CLOSE)

    def on_notify(self, payload: str) -> None:
        try:
            self._inbox.put_nowait(payload)
        except asyncio.QueueFull:  # the consumer is stuck: tell everybody to fetch again
            for sub in self._subscribers:
                sub.push(json.dumps({"type": "resync", "at": _now(), "data": {"reason": "bulk_change"}}))

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                payload = await asyncio.wait_for(self._inbox.get(), timeout=1)
            except TimeoutError:
                continue
            try:
                await self._dispatch(payload)
            except Exception as exc:  # one bad event must not stop the hub
                log.warning("event dropped (%s)", type(exc).__name__)

    async def _dispatch(self, payload: str) -> None:
        body = json.loads(payload)
        audience = body.pop("audience", None)
        if "data" not in body:
            loader = self._loaders.get(body["type"])
            loaded = await loader(self._engine, body["id"]) if loader else None
            if loaded is None:
                return
            body = {"type": body["type"], "at": body["at"], "data": loaded[0]}
            audience = audience or loaded[1]
        message = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        for sub in list(self._subscribers):
            if (
                audience is None
                or sub.user_id in audience["users"]
                or (audience["admin"] and sub.is_admin)
            ):
                sub.push(message)
