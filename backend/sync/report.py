"""`python -m backend.sync.report`: a summary that is safe to share. Counts and timings only.

It never prints a file name, folder, path, date or place. Dates are summarised as how many photos
have a date from each source and precision, never what the dates are.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


async def build(engine: AsyncEngine, settings: Any = None) -> dict[str, Any]:
    async def one(conn, sql: str, **p):
        return (await conn.execute(text(sql), p)).scalar()

    async def table(conn, sql: str) -> dict[str, int]:
        return {str(k): int(v) for k, v in (await conn.execute(text(sql))).all()}

    out: dict[str, Any] = {}
    async with engine.connect() as c:
        out["assets"] = await one(c, "SELECT count(*) FROM assets")
        out["files_by_status"] = await table(
            c, "SELECT status, count(*) FROM asset_files GROUP BY 1 ORDER BY 1"
        )
        out["duplicate_copies"] = await one(
            c,
            """SELECT coalesce(sum(n - 1), 0) FROM (SELECT count(*) n FROM asset_files
               WHERE status = 'present' GROUP BY asset_id HAVING count(*) > 1) d""",
        )
        out["assets_with_duplicates"] = await one(
            c,
            """SELECT count(*) FROM (SELECT 1 FROM asset_files WHERE status = 'present'
               GROUP BY asset_id HAVING count(*) > 1) d""",
        )
        out["earlier_edit_pairs"] = await one(
            c, "SELECT count(*) FROM assets WHERE derivation_kind = 'earlier_edit'"
        )
        out["replaced_assets"] = await one(c, "SELECT count(*) FROM assets WHERE replaces_id IS NOT NULL")
        out["folders"] = await one(c, "SELECT count(*) FROM folders")
        # Counts per source (never a name or a path): the sources are numbered in the order they were made.
        out["sources"] = {
            str(r.id): {
                "scope": r.scope,
                "in_use": r.removed_at is None,
                "has_path": r.path is not None,
                "files_present": r.present,
                "files_missing": r.missing,
            }
            for r in (
                await c.execute(
                    text(
                        """SELECT s.id, s.scope, s.removed_at, s.path,
                                  count(f.id) FILTER (WHERE f.status = 'present') AS present,
                                  count(f.id) FILTER (WHERE f.status = 'missing') AS missing
                           FROM sources s LEFT JOIN asset_files f ON f.source_id = s.id
                           GROUP BY s.id ORDER BY s.id"""
                    )
                )
            ).all()
        }

        scans = (
            (
                await c.execute(
                    text(
                        """SELECT id, source_id, status, error, files_seen, files_added, files_changed,
                              files_moved, files_missing, files_failed,
                              extract(epoch FROM (coalesce(finished_at, now()) - started_at)) AS seconds
                       FROM scan_runs ORDER BY id DESC LIMIT 5"""
                    )
                )
            )
            .mappings()
            .all()
        )
        out["scans_last5"] = [
            {
                "source_id": s["source_id"],
                "status": s["status"],
                "error": s["error"],
                "files_seen": s["files_seen"],
                "files_added": s["files_added"],
                "files_changed": s["files_changed"],
                "files_moved": s["files_moved"],
                "files_missing": s["files_missing"],
                "files_failed": s["files_failed"],
                "seconds": round(float(s["seconds"]), 1),
                "files_per_second": round(s["files_seen"] / float(s["seconds"]), 1) if s["seconds"] else None,
            }
            for s in scans
        ]
        out["issues_by_code"] = await table(c, "SELECT code, count(*) FROM scan_issues GROUP BY 1 ORDER BY 1")
        out["date_coverage"] = {
            "total": out["assets"],
            "with_date": await one(c, "SELECT count(*) FROM assets WHERE taken_at IS NOT NULL"),
            "by_source": await table(
                c, "SELECT coalesce(taken_source, 'none'), count(*) FROM assets GROUP BY 1 ORDER BY 1"
            ),
            "by_precision": await table(
                c, "SELECT coalesce(taken_precision, 'none'), count(*) FROM assets GROUP BY 1 ORDER BY 1"
            ),
            "claims_by_source": await table(
                c, "SELECT source, count(*) FROM asset_dates GROUP BY 1 ORDER BY 1"
            ),
            "metadata_read": await one(c, "SELECT count(*) FROM assets WHERE metadata_at IS NOT NULL"),
        }
        with_gps = await one(c, "SELECT count(*) FROM assets WHERE lat IS NOT NULL")
        out["gps_coverage"] = {
            "with_position": with_gps,
            "percent": round(100.0 * with_gps / out["assets"], 1) if out["assets"] else None,
            "by_source": await table(
                c, "SELECT coalesce(location_source, 'none'), count(*) FROM assets GROUP BY 1 ORDER BY 1"
            ),
        }
        out["camera_known"] = await one(c, "SELECT count(*) FROM assets WHERE camera_make IS NOT NULL")
        out["rule_tags"] = await table(
            c,
            "SELECT t.kind, count(*) FROM asset_tags a JOIN tags t ON t.id = a.tag_id "
            "WHERE a.source = 'rule' GROUP BY 1 ORDER BY 1",
        )
        out["event_tags"] = {
            "tags_created": await one(c, "SELECT count(*) FROM tags WHERE kind = 'event'"),
            "assets_with_event_tag": await one(
                c,
                """SELECT count(DISTINCT a.asset_id) FROM asset_tags a JOIN tags t ON t.id = a.tag_id
                   WHERE t.kind = 'event' AND a.status <> 'rejected'""",
            ),
            "rule_rows_rejected_by_people": await one(
                c,
                """SELECT count(*) FROM asset_tags a JOIN tags t ON t.id = a.tag_id
                   WHERE t.kind = 'event' AND a.status = 'rejected'""",
            ),
        }
        jobs: dict[str, dict[str, int]] = {}
        for jt, st, n in (
            await c.execute(text("SELECT job_type, status, count(*) FROM jobs GROUP BY 1, 2 ORDER BY 1, 2"))
        ).all():
            jobs.setdefault(jt, {})[st] = int(n)
        out["jobs"] = jobs
        out["file_operations"] = await table(
            c, "SELECT status, count(*) FROM fs_operations GROUP BY 1 ORDER BY 1"
        )
    return out


def _lines(d: Any, indent: int = 0) -> list[str]:
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(d, dict):
        for k, v in d.items():
            if isinstance(v, (dict, list)):
                lines.append(f"{pad}{k}:")
                lines += _lines(v, indent + 1)
            else:
                lines.append(f"{pad}{k}: {v}")
    elif isinstance(d, list):
        for i, v in enumerate(d):
            lines.append(f"{pad}- #{i}")
            lines += _lines(v, indent + 1)
    return lines


async def _main(as_json: bool) -> int:
    from backend.core.config import Settings
    from backend.core.db import make_engine

    settings = Settings()  # type: ignore[call-arg]
    engine = make_engine(settings)
    try:
        data = await build(engine, settings)
    finally:
        await engine.dispose()
    print(json.dumps(data, indent=2, sort_keys=True) if as_json else "\n".join(_lines(data)))
    return 0


def main() -> None:
    sys.exit(asyncio.run(_main("--json" in sys.argv[1:])))


if __name__ == "__main__":
    main()
