"""`AssetFilter` and `AssetSort` from docs/openapi.yaml, turned into parameterised SQL.

Only constants are put into SQL text; every value from the client is a bind parameter.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from backend.api.common import Id
from backend.api.errors import ApiError
from backend.api.guard import CurrentUser
from backend.core.visibility import visible_file

SortName = Literal["taken_desc", "taken_asc", "added_desc", "name_asc", "set_order"]


class FoundByScans(BaseModel):
    """Photos that scans with `after` < ID <= `through` added or changed (migration 0015)."""

    model_config = ConfigDict(extra="forbid")

    after: Annotated[int, Field(ge=0, le=2**62)] = 0
    through: Id
    kind: Literal["added", "changed"] | None = None
    source_id: Id | None = None  # only photos found by scans of this source (0016)

    @model_validator(mode="after")
    def _range(self):
        if self.after >= self.through:
            raise ValueError("after must be below through")
        return self


class AssetFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    media_kind: Literal["all", "image", "video"] = "all"  # 0017: `all` is no condition
    taken_from: date | None = None
    taken_to: date | None = None  # inclusive
    undated: bool | None = None
    folder_id: Id | None = None
    include_subfolders: bool = True
    set_id: Id | None = None
    tag_ids: Annotated[list[Id], Field(max_length=20)] | None = None
    person_ids: Annotated[list[Id], Field(max_length=20)] | None = None
    person_any: Annotated[
        list[Annotated[list[Id], Field(min_length=1, max_length=100)]], Field(max_length=20)
    ] | None = None
    include_suggested_people: bool = False
    include_probable_videos: bool = False  # person_ids / person_any also match guessed people of videos
    face_cluster_id: Id | None = None
    place_id: Id | None = None
    bbox: list[float] | None = None
    has_location: bool | None = None
    favourite: bool | None = None
    min_rating: Annotated[int, Field(ge=1, le=5)] | None = None
    camera_model: Annotated[str, Field(max_length=100)] | None = None
    versions: Literal["latest", "all"] = "latest"
    unreadable: bool | None = None  # only true is a condition
    missing: bool = False
    found_by_scans: FoundByScans | None = None

    @field_validator("bbox")
    @classmethod
    def _bbox(cls, v: list[float] | None) -> list[float] | None:
        if v is None:
            return v
        west, south, east, north = v if len(v) == 4 else (None,) * 4
        if west is None or not (-180 <= west <= 180 and -180 <= east <= 180):
            raise ValueError("bbox")
        if not (-90 <= south <= north <= 90):
            raise ValueError("bbox")
        return v


@dataclass(frozen=True)
class SortSpec:
    expr: str  # SQL for the sort key; never nullable except taken
    kind: str  # cursor key type: timestamp, timestamptz, text, int
    desc: bool
    nullable: bool = False
    join: str = ""


_NAME_KEY = (
    "(coalesce((SELECT min(mm_path_key(nf.file_name)) FROM asset_files nf"
    ' WHERE nf.asset_id = a.id), \'\') COLLATE "C")'
)
SORTS = {
    "taken_desc": SortSpec("a.taken_at", "timestamp", True, nullable=True),
    "taken_asc": SortSpec("a.taken_at", "timestamp", False, nullable=True),
    "added_desc": SortSpec("a.created_at", "timestamptz", True),
    "name_asc": SortSpec(_NAME_KEY, "text", False),
    "set_order": SortSpec(
        "si.position", "int", False, join="JOIN set_items si ON si.set_id = :set_id AND si.asset_id = a.id"
    ),
}

SUMMARY_COLUMNS = (
    "a.id, a.asset_type, a.duration_ms, a.width, a.height, a.taken_at, a.taken_precision,"
    " coalesce((SELECT max(h.version) FROM photo_edit_history h WHERE h.asset_id = a.id), 0)"
    " AS edit_version, (a.previews_at IS NOT NULL) AS previews_ready, a.read_error,"
    " CASE WHEN a.asset_type <> 'video' THEN NULL WHEN a.playback_at IS NOT NULL THEN 'ready'"
    " WHEN a.playback_error IS NOT NULL THEN 'failed' ELSE 'pending' END AS playback,"
    " CASE WHEN a.asset_type = 'video' THEN ARRAY(SELECT vp.person_id FROM video_people vp"
    " WHERE vp.asset_id = a.id AND vp.status = 'probable' ORDER BY vp.person_id)"
    " ELSE CAST('{}' AS bigint[]) END AS probable_person_ids,"
    " coalesce(us.is_favourite, false) AS is_favourite, us.rating AS rating"
)
SUMMARY_JOIN = "LEFT JOIN user_asset_state us ON us.asset_id = a.id AND us.user_id = :uid"


def summary_dict(row) -> dict:
    return {
        "id": row["id"],
        "asset_type": row["asset_type"],
        "duration_ms": row["duration_ms"],
        "playback": row["playback"],
        "probable_person_ids": list(row["probable_person_ids"]),
        "width": row["width"],
        "height": row["height"],
        "taken_at": None if row["taken_at"] is None else row["taken_at"].isoformat(),
        "taken_precision": row["taken_precision"],
        "edit_version": row["edit_version"],
        "previews_ready": row["previews_ready"],
        "read_error": row["read_error"],
        "is_favourite": row["is_favourite"],
        "rating": row["rating"],
    }


async def check_set_visible(conn: AsyncConnection, set_id: int, user_id: int) -> None:
    """A deleted set does not exist for anyone."""
    row = (
        await conn.execute(
            text(
                "SELECT 1 FROM sets WHERE id = :id AND deleted_at IS NULL"
            ),
            {"id": set_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", "no such set")


async def check_face_cluster(conn: AsyncConnection, cluster_id: int, *, lock: bool = False) -> None:
    """A group of the active face model; regrouping replaces every group, so old IDs are 404.

    `lock` reads the row FOR SHARE: a regrouping (DELETE FROM face_clusters) then waits until this
    transaction ends, so the photos collected next belong to the group that was checked. Nothing
    here takes another lock that regrouping holds, so the two cannot deadlock.
    """
    row = (
        await conn.execute(
            text(
                "SELECT 1 FROM face_clusters WHERE id = :id AND model_id ="
                " (SELECT id FROM ai_models WHERE kind = 'face' AND is_active)"
                + (" FOR SHARE" if lock else "")
            ),
            {"id": cluster_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", "no such group; groups are replaced by regrouping")


async def _people_groups(conn: AsyncConnection, ids: list[int]) -> list[list[int]]:
    """For each person: their id, the person they were merged into and everybody merged into that."""
    rows = await conn.execute(
        text(
            """
            WITH RECURSIVE up(req, id, depth) AS (
              SELECT r, r, 0 FROM unnest(CAST(:ids AS bigint[])) AS r
              UNION
              SELECT up.req, p.merged_into_id, up.depth + 1
              FROM up JOIN persons p ON p.id = up.id
              WHERE p.merged_into_id IS NOT NULL AND up.depth < 50),
            roots AS (SELECT DISTINCT ON (req) req, id AS root FROM up ORDER BY req, depth DESC),
            down(req, id) AS (
              SELECT req, root FROM roots
              UNION
              SELECT d.req, p.id FROM down d JOIN persons p ON p.merged_into_id = d.id)
            SELECT req, array_agg(id) AS ids FROM down GROUP BY req
            """
        ),
        {"ids": ids},
    )
    found = {r.req: list(r.ids) for r in rows}
    return [found.get(i, [i]) for i in dict.fromkeys(ids)]


VIDEO_CONFIRMED = ("confirmed",)
VIDEO_WITH_GUESSES = ("confirmed", "probable")


def video_statuses(probable: bool) -> tuple[str, ...]:
    return VIDEO_WITH_GUESSES if probable else VIDEO_CONFIRMED


def person_condition(
    group: str, statuses: str = "ARRAY['confirmed']", *, videos: bool = True,
    video_status: tuple[str, ...] = VIDEO_CONFIRMED,
) -> str:
    """The photo or video shows one of the people of `group` (a bind parameter holding a bigint[]):
    a face with one of `statuses` (a bind parameter or a literal text[]) or, with `videos`, a video
    in which one of them has a `video_people` row with one of `video_status` (confirmed; probable too
    only with `include_probable_videos`, 2026-12-29). docs/architecture.md, "Guesses count only when
    confirmed".

    Callers pass `videos=False` when `people_with_videos` found no such row for the group: the plain
    face condition plans as a semi-join, the OR does not, so the common case keeps its speed."""
    lit = ", ".join(f"'{s}'" for s in video_status)  # constants from this module

    faces = (
        f"EXISTS (SELECT 1 FROM faces fc WHERE fc.asset_id = a.id"
        f" AND fc.person_id = ANY(CAST({group} AS bigint[]))"
        f" AND fc.person_status = ANY(CAST({statuses} AS text[])))"
    )
    if not videos:
        return faces
    return (
        f"({faces} OR (a.asset_type = 'video' AND EXISTS (SELECT 1 FROM video_people vp"
        f" WHERE vp.asset_id = a.id AND vp.person_id = ANY(CAST({group} AS bigint[]))"
        f" AND vp.status IN ({lit}))))"
    )


async def people_with_videos(
    conn: AsyncConnection, groups: list[list[int]], video_status: tuple[str, ...] = VIDEO_CONFIRMED
) -> list[bool]:
    """For each group of people: is one of them in any video with one of `video_status`? One indexed
    read (`video_people_person`), so the person conditions add the video part only where it can match."""
    flat = sorted({i for g in groups for i in g})
    if not flat:
        return [False] * len(groups)
    have = set(
        (
            await conn.execute(
                text(
                    "SELECT DISTINCT v.person_id FROM video_people v"
                    " WHERE v.person_id = ANY(CAST(:ids AS bigint[]))"
                    " AND v.status = ANY(CAST(:st AS text[]))"
                ),
                {"ids": flat, "st": list(video_status)},
            )
        ).scalars()
    )
    return [any(i in have for i in g) for g in groups]


async def build_where(
    conn: AsyncConnection,
    f: AssetFilter,
    user: CurrentUser,
    *,
    ordered_by_set: bool = False,
    lock_cluster: bool = False,
) -> tuple[list[str], dict]:
    """WHERE conditions (joined with AND) and their parameters. `a` is the assets table.

    `versions: all` is for the admin only (403 for members): hidden originals count then.
    """
    user_id = user.id
    latest = f.versions == "latest"
    if not latest and not user.is_admin:
        raise ApiError(403, "forbidden", "versions: all is for the admin")
    where: list[str] = []
    p: dict = {"uid": user_id}

    if f.media_kind != "all":  # a constant from the Literal; `video` uses the partial index
        where.append(f"a.asset_type = '{f.media_kind}'")
    if f.set_id is not None:
        await check_set_visible(conn, f.set_id, user_id)
        p["set_id"] = f.set_id
        if not ordered_by_set:
            where.append("EXISTS (SELECT 1 FROM set_items sx WHERE sx.set_id = :set_id"
                         " AND sx.asset_id = a.id)")
    if f.taken_from is not None:
        where.append("a.taken_at >= CAST(:taken_from AS date)")
        p["taken_from"] = f.taken_from
    if f.taken_to is not None:
        where.append("a.taken_at < CAST(:taken_to AS date) + 1")
        p["taken_to"] = f.taken_to
    if f.undated:
        where.append("a.taken_at IS NULL")

    # Files: normally the photo needs a present copy; `missing` wants photos with none. With
    # `latest`, only visible files (not in an [Originals] folder) count, for every condition.
    file_conds = ["f.asset_id = a.id"]
    if latest:
        file_conds.append(visible_file("f"))
    if f.folder_id is not None:
        p["folder_id"] = f.folder_id
        if f.include_subfolders:
            file_conds.append(
                "f.folder_id IN (WITH RECURSIVE t(id) AS (SELECT CAST(:folder_id AS bigint)"
                " UNION ALL SELECT c.id FROM folders c JOIN t ON c.parent_id = t.id)"
                " SELECT id FROM t)"
            )
        else:
            file_conds.append("f.folder_id = :folder_id")
    if f.missing:
        gone = "pf.asset_id = a.id AND pf.status = 'present'"
        gone += f" AND {visible_file('pf')}" if latest else ""
        where.append(f"NOT EXISTS (SELECT 1 FROM asset_files pf WHERE {gone})")
    else:
        file_conds.append("f.status = 'present'")
    if not f.missing or f.folder_id is not None or latest:
        where.append(f"EXISTS (SELECT 1 FROM asset_files f WHERE {' AND '.join(file_conds)})")

    if f.tag_ids:
        ids = list(dict.fromkeys(f.tag_ids))
        where.append(
            "(SELECT count(*) FROM asset_tags t WHERE t.asset_id = a.id"
            " AND t.tag_id = ANY(CAST(:tag_ids AS bigint[])) AND t.status <> 'rejected') = :tag_n"
        )
        p["tag_ids"], p["tag_n"] = ids, len(ids)
    if f.person_ids or f.person_any:
        statuses = ["confirmed", "suggested"] if f.include_suggested_people else ["confirmed"]
        p["person_status"] = statuses
        every = list(dict.fromkeys([*(f.person_ids or []), *(i for e in f.person_any or [] for i in e)]))
        groups = dict(zip(dict.fromkeys(every), await _people_groups(conn, every), strict=True))
        singles = [groups[i] for i in dict.fromkeys(f.person_ids or [])]
        entries = [sorted({m for i in entry for m in groups[i]}) for entry in f.person_any or []]
        wanted = singles + entries
        vs = video_statuses(f.include_probable_videos)
        for n, (group, videos) in enumerate(zip(wanted, await people_with_videos(conn, wanted, vs), strict=True)):
            where.append(person_condition(f":pg{n}", ":person_status", videos=videos, video_status=vs))
            p[f"pg{n}"] = group
    if f.face_cluster_id is not None:
        await check_face_cluster(conn, f.face_cluster_id, lock=lock_cluster)
        where.append(
            "EXISTS (SELECT 1 FROM faces fcl WHERE fcl.cluster_id = :face_cluster_id"
            " AND fcl.asset_id = a.id AND fcl.decided_by IS NULL AND fcl.model_id ="
            " (SELECT id FROM ai_models WHERE kind = 'face' AND is_active))"
        )
        p["face_cluster_id"] = f.face_cluster_id
    if f.place_id is not None:
        where.append(
            "a.place_id IN (WITH RECURSIVE t(id) AS (SELECT CAST(:place_id AS bigint)"
            " UNION ALL SELECT c.id FROM places c JOIN t ON c.parent_id = t.id) SELECT id FROM t)"
        )
        p["place_id"] = f.place_id
    if f.bbox is not None:
        west, south, east, north = f.bbox
        where.append("a.lat BETWEEN :south AND :north")
        where.append("a.lon BETWEEN :west AND :east" if west <= east
                     else "(a.lon >= :west OR a.lon <= :east)")
        p.update(west=west, south=south, east=east, north=north)
    if f.has_location is not None:
        where.append("a.lat IS NOT NULL" if f.has_location else "a.lat IS NULL")
    if f.unreadable:
        where.append("a.read_error IS NOT NULL")
    if f.favourite:  # false means no condition, like `undated`
        where.append("coalesce(us.is_favourite, false)")
    if f.min_rating is not None:
        where.append("us.rating >= :min_rating")
        p["min_rating"] = f.min_rating
    if f.camera_model is not None:
        where.append("lower(a.camera_model) = lower(CAST(:camera_model AS text))")
        p["camera_model"] = f.camera_model
    if f.found_by_scans is not None:
        where.append(scan_range_condition(f.found_by_scans.kind, f.found_by_scans.source_id is not None))
        p.update(scan_after=f.found_by_scans.after, scan_through=f.found_by_scans.through)
        if f.found_by_scans.source_id is not None:
            p["scan_source"] = f.found_by_scans.source_id
    return where, p


def _scan_rows(alias: str, kind: str | None, by_source: bool = False) -> str:
    k = f" AND {alias}.kind = '{kind}'" if kind else ""
    if by_source:  # joined to scan_runs by its primary key
        return (
            f"EXISTS (SELECT 1 FROM scan_assets {alias}"
            f" JOIN scan_runs r{alias} ON r{alias}.id = {alias}.scan_run_id"
            f" WHERE {alias}.asset_id = a.id AND {alias}.scan_run_id > :scan_after"
            f" AND {alias}.scan_run_id <= :scan_through AND r{alias}.source_id = :scan_source{k})"
        )
    return (
        f"EXISTS (SELECT 1 FROM scan_assets {alias} WHERE {alias}.asset_id = a.id"
        f" AND {alias}.scan_run_id > :scan_after AND {alias}.scan_run_id <= :scan_through{k})"
    )


def scan_range_condition(kind: str | None, by_source: bool = False) -> str:
    """Photos found in the scan range (:scan_after, :scan_through]. A photo both added and changed
    in the range counts once, as added. `kind` is a constant from the schema's Literal. With
    `by_source` only the scans of `:scan_source` count (for `changed`, an `added` row of any source
    in the range still makes the photo `added`)."""
    if kind == "changed":
        return f"{_scan_rows('sa', 'changed', by_source)} AND NOT {_scan_rows('sb', 'added')}"
    return _scan_rows("sa", kind, by_source)


def keyset(
    spec: SortSpec,
    cursor: tuple | None,
    p: dict,
    *,
    backwards: bool = False,
    inclusive: bool = False,
) -> str | None:
    """The condition for rows after the cursor in the order of `spec`.

    `backwards`: the rows before it instead. `inclusive`: the cursor row itself is included.
    Undated photos (null key) come last in both date sorts.
    """
    if cursor is None:
        return None
    key, last_id = cursor[0], cursor[1]
    desc = spec.desc != backwards  # the direction in which the condition runs
    op = "<" if desc else ">"
    id_op = op + "=" if inclusive else op
    cast = f"CAST(:ck AS {spec.kind})"
    p.update(ck=key, cid=last_id)
    if not spec.nullable:
        return f"({spec.expr}, a.id) {id_op} ({cast}, :cid)"
    if key is None:  # inside the undated photos, which come last
        inside = f"({spec.expr} IS NULL AND a.id {id_op} :cid)"
        return f"({inside} OR {spec.expr} IS NOT NULL)" if backwards else inside
    # A row comparison can use the index range; plain OR conditions scan from the far end.
    row = f"({spec.expr}, a.id) {id_op} ({cast}, :cid)"
    return row if backwards else f"({row} OR {spec.expr} IS NULL)"


def order_by(spec: SortSpec, *, backwards: bool = False) -> str:
    desc = spec.desc != backwards
    direction = "DESC" if desc else "ASC"
    nulls = (" NULLS FIRST" if backwards else " NULLS LAST") if spec.nullable else ""
    return f"{spec.expr} {direction}{nulls}, a.id {direction}"
