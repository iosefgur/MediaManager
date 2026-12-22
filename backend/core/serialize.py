"""Row to JSON shapes shared by the API and the event hub."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any


def iso(value: datetime | None) -> str | None:
    """RFC 3339 UTC for instants."""
    if value is None:
        return None
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def local_iso(value: datetime | None) -> str | None:
    """LocalDateTime: wall-clock time with no zone."""
    return None if value is None else value.isoformat()


def job_dict(row: Mapping[str, Any]) -> dict:
    progress = row["progress"]
    if not (
        isinstance(progress, dict)
        and isinstance(progress.get("done"), int)
        and isinstance(progress.get("total"), int)
    ):
        progress = None
    else:
        progress = {k: v for k, v in progress.items() if k in ("done", "total", "failed")}
    return {
        "id": row["id"],
        "job_type": row["job_type"],
        "status": row["status"],
        "asset_id": row["asset_id"],
        "attempts": row["attempts"],
        "max_attempts": row["max_attempts"],
        "progress": progress,
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "created_at": iso(row["created_at"]),
        "finished_at": iso(row["finished_at"]),
    }


def scan_dict(row: Mapping[str, Any]) -> dict:
    return {
        "id": row["id"],
        "source_id": row["source_id"],
        "status": row["status"],
        "folder_id": row["folder_id"],
        "files_seen": row["files_seen"],
        "files_added": row["files_added"],
        "files_changed": row["files_changed"],
        "files_moved": row["files_moved"],
        "files_missing": row["files_missing"],
        "files_failed": row["files_failed"],
        "error": row["error"],
        "started_at": iso(row["started_at"]),
        "finished_at": iso(row["finished_at"]),
    }


JOB_COLUMNS = (
    "id, job_type, status, asset_id, attempts, max_attempts, progress, error_code, "
    "error_message, created_at, finished_at"
)
SCAN_COLUMNS = (
    "id, source_id, status, folder_id, files_seen, files_added, files_changed, files_moved, files_missing, "
    "files_failed, error, started_at, finished_at"
)
