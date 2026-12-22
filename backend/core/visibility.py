"""The visibility rule of files (docs/architecture.md, "Sources", Visibility).

A file is shown only if it is not hidden as an `[Originals]` copy and its source is in use. The
condition writes nothing per file. Keep it here: every query of backend/api and backend/core that
applies "Hidden originals" builds it with `visible_file`.
"""

from __future__ import annotations

SOURCE_IN_USE = "SELECT id FROM sources WHERE removed_at IS NULL"


def visible_file(alias: str | None = None) -> str:
    """SQL for "this asset_files row is visible"; `alias` is the table alias (or none)."""
    p = f"{alias}." if alias else ""
    return f"(NOT {p}in_originals AND {p}source_id IN ({SOURCE_IN_USE}))"
