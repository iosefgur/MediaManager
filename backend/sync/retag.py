"""`python -m backend.sync.retag`: queue `derive_tags` for every asset (after the rules changed).

Prints only the number of jobs queued. Safe to repeat: jobs are deduplicated per asset.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine


async def requeue_all(engine: AsyncEngine) -> int:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text("""SELECT count(enqueue_job('derive_tags', 'asset:' || id, id)) FROM assets""")
            )
        ).scalar_one()


async def _main() -> None:
    from backend.core.config import Settings
    from backend.core.db import make_engine

    engine = make_engine(Settings())  # type: ignore[call-arg]
    try:
        print(f"derive_tags jobs queued: {await requeue_all(engine)}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
