"""`python -m backend.sync.redate`: read the dates of already scanned photos again.

Use it after the date rules changed. It only queues `extract_metadata` jobs (the job runner, i.e.
the server or `backend.core.cli scan --wait`, does the reading); each job rewrites the automatic
claims (exif, video_tags, xmp, file name, folder) and removes the ones the rules no longer accept. Dates that
a person set are never touched: they live in `asset_dates` rows with source 'human'.

  python -m backend.sync.redate            photos and videos that have a file date
  python -m backend.sync.redate --all      every photo that has a file on disk
  python -m backend.sync.redate --asset 6  one photo

Prints only the number of jobs queued. Safe to repeat: jobs are deduplicated per asset.
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

_PRESENT = "EXISTS (SELECT 1 FROM asset_files af WHERE af.asset_id = a.id AND af.status = 'present')"


async def requeue(engine: AsyncEngine, *, all_assets: bool = False, asset_id: int | None = None) -> int:
    if asset_id is not None:
        where, params = f"a.id = :a AND {_PRESENT}", {"a": asset_id}
    elif all_assets:
        where, params = _PRESENT, {}
    else:
        where = (
            f"{_PRESENT} AND EXISTS (SELECT 1 FROM asset_dates d WHERE d.asset_id = a.id"  # noqa: S608 - constants only
            " AND d.source IN ('exif', 'video_tags', 'xmp', 'file_name') AND d.status = 'auto')"
        )
        params = {}
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT count(enqueue_job('extract_metadata', 'asset:' || a.id, a.id))"  # noqa: S608 - constants only
                    f" FROM assets a WHERE {where}"
                ),
                params,
            )
        ).scalar_one()


async def _main(args: argparse.Namespace) -> None:
    from backend.core.config import Settings
    from backend.core.db import make_engine

    engine = make_engine(Settings())  # type: ignore[call-arg]
    try:
        n = await requeue(engine, all_assets=args.all, asset_id=args.asset)
        print(f"extract_metadata jobs queued: {n}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="python -m backend.sync.redate")
    parser.add_argument("--all", action="store_true", help="every photo, not only those with a file date")
    parser.add_argument("--asset", type=int, help="one asset id")
    asyncio.run(_main(parser.parse_args()))
