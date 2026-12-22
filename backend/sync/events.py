"""Live events (docs/events.md). Sent with pg_notify in the transaction that changes the data."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def notify(
    conn: AsyncConnection, event_type: str, data: dict[str, Any], *, admin_only: bool = False
) -> None:
    body: dict[str, Any] = {"type": event_type, "at": datetime.now(UTC).isoformat(), "data": data}
    if admin_only:
        body["audience"] = {"users": [], "admin": True}  # same envelope as backend.core.events.publish
    payload = json.dumps(body, default=str)
    if len(payload.encode()) > 7500:  # PostgreSQL limits a notification to 8,000 bytes
        return
    await conn.execute(text("SELECT pg_notify('mm_events', CAST(:p AS text))"), {"p": payload})


async def notify_scan(conn: AsyncConnection, run_id: int) -> None:
    row = (
        (
            await conn.execute(
                text(
                    """SELECT id, status, folder_id, files_seen, files_added, files_changed, files_moved,
                          files_missing, files_failed, error, started_at, finished_at
                   FROM scan_runs WHERE id = :id"""
                ),
                {"id": run_id},
            )
        )
        .mappings()
        .first()
    )
    if row is not None:
        # To everyone: members may start a scan and are told what it found. Counts and the folder ID
        # only, no paths.
        await notify(conn, "scan.changed", dict(row))


async def notify_assets(conn: AsyncConnection, asset_ids: list[int], aspects: list[str]) -> None:
    ids = asset_ids[:200]
    if ids:
        await notify(conn, "asset.changed", {"asset_ids": ids, "aspects": aspects})
