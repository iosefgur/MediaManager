"""Rule-based tags: season, time of day and event (from folder names).

Rules only ever touch rows with `decided_by IS NULL` and source 'rule'. A tag a person confirmed or
rejected stays as it is, and so does a tag from another source (for example the AI).
Place tags need the place database and come later.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .event_tags import event_name_for_path

SEASONS = ("Winter", "Spring", "Summer", "Autumn")
TIMES_OF_DAY = ("Morning", "Afternoon", "Evening", "Night")


def season_of(taken_at: datetime, lat: float | None) -> str:
    """Meteorological seasons; reversed for photos south of the equator."""
    m = taken_at.month
    north = (
        "Winter",
        "Winter",
        "Spring",
        "Spring",
        "Spring",
        "Summer",
        "Summer",
        "Summer",
        "Autumn",
        "Autumn",
        "Autumn",
        "Winter",
    )[m - 1]
    if lat is not None and lat < 0:
        return {"Winter": "Summer", "Summer": "Winter", "Spring": "Autumn", "Autumn": "Spring"}[north]
    return north


def time_of_day_of(taken_at: datetime) -> str:
    h = taken_at.hour
    if 5 <= h < 12:
        return "Morning"
    if 12 <= h < 17:
        return "Afternoon"
    if 17 <= h < 21:
        return "Evening"
    return "Night"


def rule_tags(taken_at: datetime | None, precision: str | None, lat: float | None) -> list[tuple[str, str]]:
    """[(tag name, tag kind)]. Season needs at least month precision; time of day at least minute."""
    out: list[tuple[str, str]] = []
    if taken_at is None or precision is None:
        return out
    if precision in ("month", "day", "minute", "second"):
        out.append((season_of(taken_at, lat), "season"))
    if precision in ("minute", "second"):
        out.append((time_of_day_of(taken_at), "time_of_day"))
    return out


async def wanted_tags(conn: AsyncConnection, asset_id: int) -> list[tuple[str, str]]:
    """[(tag name, kind)] the rules want for the asset now: season, time of day, events."""
    row = (
        await conn.execute(
            text("SELECT taken_at, taken_precision, lat FROM assets WHERE id = :i"), {"i": asset_id}
        )
    ).first()
    if row is None:
        return []
    wanted = rule_tags(row.taken_at, row.taken_precision, row.lat)
    paths = (
        (
            await conn.execute(
                text(
                    "SELECT relative_path FROM asset_files "
                    "WHERE asset_id = :i AND status = 'present' ORDER BY id"
                ),
                {"i": asset_id},
            )
        )
        .scalars()
        .all()
    )
    for event in sorted({e for e in map(event_name_for_path, paths) if e}):
        wanted.append((event, "event"))
    return wanted


async def _renamed_stand_in(conn: AsyncConnection, name: str, kind: str) -> int | None:
    """A tag a person renamed that stands for the rule tag `name`, or None.

    A tag changed by a person (`revision > 1`, not made by a person) that rules attached to photos
    is theirs now. It stands for `name` if most photos carrying it through a rule want `name`
    (checked on up to 20 of them), so a rename such as "Summer" to "Sommer" is not undone by
    creating "Summer" again. A tag that only had its kind changed keeps its name and is found by
    name before this is asked.
    """
    candidates = (
        (
            await conn.execute(
                text(
                    """SELECT t.id FROM tags t
                       WHERE t.kind = :k AND t.created_by IS NULL AND t.revision > 1
                         AND EXISTS (SELECT 1 FROM asset_tags r WHERE r.tag_id = t.id AND r.source = 'rule')
                       ORDER BY t.id LIMIT 20"""
                ),
                {"k": kind},
            )
        )
        .scalars()
        .all()
    )
    want = (
        await conn.execute(text("SELECT mm_search_key(:n)"), {"n": name})
    ).scalar_one()
    for tag_id in candidates:
        carriers = (
            (
                await conn.execute(
                    text(
                        """SELECT asset_id FROM asset_tags WHERE tag_id = :t AND source = 'rule'
                           ORDER BY asset_id LIMIT 20"""
                    ),
                    {"t": tag_id},
                )
            )
            .scalars()
            .all()
        )
        hits = 0
        for other in carriers:
            keys = (
                (
                    await conn.execute(
                        text("SELECT mm_search_key(n) FROM unnest(CAST(:names AS text[])) n"),
                        {"names": [n for n, k in await wanted_tags(conn, other) if k == kind]},
                    )
                )
                .scalars()
                .all()
            )
            hits += want in keys
        if carriers and hits * 2 > len(carriers):
            return tag_id
    return None


async def _tag_for(conn: AsyncConnection, name: str, kind: str) -> int:
    """The tag for a rule name: the one of that name (ignoring case), a tag a person renamed from it,
    or a new one."""
    found = (
        await conn.execute(text("SELECT id FROM tags WHERE search_key = mm_search_key(:n)"), {"n": name})
    ).scalar()
    if found is not None:
        return found
    stand_in = await _renamed_stand_in(conn, name, kind)
    if stand_in is not None:
        return stand_in
    await conn.execute(
        text("INSERT INTO tags (name, kind) VALUES (:n, :k) ON CONFLICT (search_key) DO NOTHING"),
        {"n": name, "k": kind},
    )
    return (
        await conn.execute(text("SELECT id FROM tags WHERE search_key = mm_search_key(:n)"), {"n": name})
    ).scalar_one()


async def derive_tags(conn: AsyncConnection, asset_id: int) -> int:
    """Bring the asset's rule tags in line with its effective date and location. Returns changes made.

    A tag a person changed (renamed, or its kind changed) is theirs: the rules never take it off a
    photo and never create its old name again. The exception is the fixed names of the rules
    themselves (seasons, times of day), whose kind may be changed freely.
    """
    wanted = await wanted_tags(conn, asset_id)
    wanted_ids: list[int] = []
    for name, kind in wanted:
        tag_id = await _tag_for(conn, name, kind)
        if tag_id not in wanted_ids:
            wanted_ids.append(tag_id)
    changes = 0
    # Remove stale rule results: undecided, from a rule, no longer wanted, and not on a tag a
    # person changed.
    res = await conn.execute(
        text(
            """DELETE FROM asset_tags at USING tags t
               WHERE t.id = at.tag_id
                 AND at.asset_id = :a AND at.source = 'rule' AND at.decided_by IS NULL
                 AND at.tag_id <> ALL (CAST(:keep AS bigint[]))
                 AND NOT (t.revision > 1
                          AND t.search_key <> ALL (
                              SELECT mm_search_key(c) FROM unnest(CAST(:fixed AS text[])) c))"""
        ),
        {"a": asset_id, "keep": wanted_ids, "fixed": list(SEASONS + TIMES_OF_DAY)},
    )
    changes += res.rowcount or 0
    for tag_id in wanted_ids:
        res = await conn.execute(
            text(
                """INSERT INTO asset_tags (asset_id, tag_id, source, status)
                   VALUES (:a, :t, 'rule', 'auto') ON CONFLICT (asset_id, tag_id) DO NOTHING"""
            ),
            {"a": asset_id, "t": tag_id},
        )
        changes += res.rowcount or 0
    return changes
