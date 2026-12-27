"""Test fixtures for any backend package: a throw-away migrated database named `mm_core_test_*`.

Import the fixtures in a `conftest.py`:
    from backend.core.testing import database_url, engine, settings  # noqa: F401
Environment: `MM_TEST_ADMIN_URL` (default: the dev container on port 55439).
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from backend.core.config import Settings
from backend.core.db import make_engine
from backend.core.migrate import migrate
from backend.core.sources import seed_first_source

ADMIN_URL = os.environ.get("MM_TEST_ADMIN_URL", "postgresql://postgres:dev@127.0.0.1:55439/postgres")


@pytest_asyncio.fixture(scope="session")
async def database_url() -> AsyncIterator[str]:
    name = f"mm_core_test_{uuid.uuid4().hex[:10]}"
    try:
        admin = await asyncpg.connect(ADMIN_URL, timeout=5)
    except (OSError, asyncpg.PostgresError):
        pytest.skip("test database is not reachable")
    await admin.execute(f'CREATE DATABASE "{name}"')
    url = make_url(ADMIN_URL).set(database=name).render_as_string(hide_password=False)
    try:
        await migrate(url)
        yield url
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


@pytest.fixture(scope="session")
def settings(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Settings:
    root = tmp_path_factory.mktemp("lib")
    return Settings(
        database_url=database_url,
        library_root=root / "library",
        data_dir=root / "data",
        output_root=root / "output",
        job_poll_seconds=0.2,
        job_stop_grace_seconds=1,
        enqueue_ai_jobs=False,
    )


@pytest_asyncio.fixture(scope="session")
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    eng = make_engine(settings)
    await seed_first_source(eng, settings)  # the first source takes library_root, as at server start
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture(scope="session", autouse=True)
async def everything_scope(engine: AsyncEngine) -> None:
    """The test worlds put photos in folders that are not years ("Harbour Days", "Misc"), so the
    first source takes everything here (0021); its scope tests set and restore their own."""
    from sqlalchemy import text

    async with engine.begin() as conn:
        await conn.execute(text("UPDATE sources SET scope = 'everything', first_year = NULL WHERE id = 1"))


def library_dir(settings: Settings) -> Path:
    settings.library_root.mkdir(parents=True, exist_ok=True)
    return settings.library_root
