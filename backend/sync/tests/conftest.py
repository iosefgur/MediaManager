"""Fixtures: a throwaway PostgreSQL database per test (from a migrated template) and synthetic libraries.

Databases are named mm_sync_test_* on the dev container and dropped afterwards. Images are generated
with Pillow; no real photos are used.
"""

from __future__ import annotations

import asyncio
import os
import random
import uuid
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

ADMIN_DSN = os.environ.get("MM_TEST_ADMIN_DSN", "postgresql://postgres:dev@127.0.0.1:55439/postgres")
MIGRATIONS = Path(__file__).resolve().parents[3] / "db" / "migrations"


def _dsn_for(db: str) -> str:
    return ADMIN_DSN.rsplit("/", 1)[0] + "/" + db


async def _create_template(name: str) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(f'CREATE DATABASE "{name}"')
    finally:
        await admin.close()
    conn = await asyncpg.connect(_dsn_for(name))
    try:
        for f in sorted(MIGRATIONS.glob("[0-9]*.sql")):
            async with conn.transaction():
                await conn.execute(f.read_text(encoding="utf-8"))
    finally:
        await conn.close()


async def _drop(name: str) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    finally:
        await admin.close()


async def _clone(template: str, name: str) -> None:
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        await admin.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
    finally:
        await admin.close()


async def _drop_stale() -> None:
    """Drop mm_sync_test_* databases left by killed runs: created more than an hour ago.

    Only this suite's prefix is matched. The age is the modification time of the database's own
    directory (PostgreSQL keeps no creation time).
    """
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        names = await admin.fetch(
            r"""SELECT datname FROM pg_database
                WHERE datname LIKE 'mm\_sync\_test\_%'
                  AND (pg_stat_file('base/' || oid || '/PG_VERSION')).modification < now() - interval '1 hour'"""
        )
        for r in names:
            await admin.execute(f'DROP DATABASE IF EXISTS "{r["datname"]}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.fixture(scope="session")
def template_db():
    asyncio.run(_drop_stale())
    name = f"mm_sync_test_tpl_{uuid.uuid4().hex[:8]}"
    try:
        asyncio.run(_create_template(name))
        yield name
    finally:
        asyncio.run(_drop(name))


@dataclass
class TestSettings:
    """The subset of backend.core.config.Settings that backend.sync reads."""

    database_url: str
    library_root: Path
    data_dir: Path
    library_writable: bool = True
    first_year: int = 1997  # not read any more: the first year of a source is `sources.first_year`
    last_year: int | None = None  # not read any more: there is no upper limit
    scan_max_missing: int = 1000
    output_root: Path | None = None

    __test__ = False


def path_key_of(path: Path) -> str:
    """The `sources.path_key` of a folder: '/' separators, no trailing one, lower case."""
    return path.resolve().as_posix().rstrip("/").lower()


async def _set_first_source_path(db_name: str, path: Path) -> None:
    conn = await asyncpg.connect(_dsn_for(db_name))
    try:
        await conn.execute(
            "UPDATE sources SET path = $1, path_key = $2 WHERE output_dir = ''",
            str(path.resolve()),  # noqa: ASYNC240
            path_key_of(path),  # noqa: ASYNC240
        )
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def db(template_db):
    name = f"mm_sync_test_{uuid.uuid4().hex[:10]}"
    await _clone(template_db, name)
    engine = create_async_engine(
        "postgresql+asyncpg://" + _dsn_for(name).split("://", 1)[1], pool_size=10, max_overflow=10
    )
    try:
        yield engine, name
    finally:  # also after a failing test
        await engine.dispose()
        await _drop(name)


@pytest_asyncio.fixture
async def engine(db) -> AsyncEngine:
    return db[0]


@pytest.fixture
def settings(db, tmp_path) -> TestSettings:
    lib = tmp_path / "library"
    lib.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    out = tmp_path / "output"
    out.mkdir()
    # The server fills the first source's path from MM_LIBRARY_ROOT at its first start.
    asyncio.run(_set_first_source_path(db[1], lib))
    return TestSettings(
        database_url="postgresql://" + _dsn_for(db[1]).split("://", 1)[1],
        library_root=lib,
        data_dir=data,
        output_root=out,
    )


async def add_source(
    engine: AsyncEngine,
    root: Path,
    *,
    name: str = "Extra",
    scope: str = "everything",
    first_year: int | None = None,
) -> int:
    """Make a source for a folder (the folder must exist for a scan to read it); returns its ID."""
    async with engine.begin() as c:
        return (
            await c.execute(
                text(
                    """INSERT INTO sources (name, path, path_key, scope, first_year)
                       VALUES (:n, :p, :k, :s, :y) RETURNING id"""
                ),
                {
                    "n": name,
                    "p": str(root.resolve()),  # noqa: ASYNC240
                    "k": path_key_of(root),  # noqa: ASYNC240
                    "s": scope,
                    "y": first_year,
                },
            )
        ).scalar_one()


async def first_source_id(engine: AsyncEngine) -> int:
    async with engine.connect() as c:
        return (await c.execute(text("SELECT id FROM sources WHERE output_dir = ''"))).scalar_one()


@pytest_asyncio.fixture
async def user_id(engine) -> int:
    async with engine.begin() as c:
        return (
            await c.execute(
                text(
                    """INSERT INTO users (username, display_name, password_hash, role)
                       VALUES ('admin1', 'Admin', '$argon2id$x', 'admin') RETURNING id"""
                )
            )
        ).scalar_one()


# ---------------------------------------------------------------- synthetic library


def make_image(
    path: Path,
    seed: int = 0,
    *,
    size: tuple[int, int] = (48, 32),
    fmt: str | None = None,
    exif: dict | None = None,
    gps: dict | None = None,
    age: float = 3600.0,
    xmp: bytes | None = None,
) -> Path:
    """Write a small image whose content depends only on `seed`, and make it look `age` seconds old."""
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    img = Image.new("RGB", size)
    img.putdata(
        [(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) for _ in range(size[0] * size[1])]
    )
    kwargs: dict = {}
    ex = Image.Exif()
    sub_tags = {0x9003, 0x9004, 0x9010, 0x9011, 0xA434, 0x8827, 0x829A, 0x829D, 0x920A}
    for tag, value in (exif or {}).items():
        if tag in sub_tags:
            ex.get_ifd(0x8769)[tag] = value
        else:
            ex[tag] = value
    if gps is not None:
        ex.get_ifd(0x8825).update(gps)
    if exif or gps:
        kwargs["exif"] = ex
    if xmp is not None:
        kwargs["xmp"] = xmp
    fmt = fmt or {
        "jpg": "JPEG",
        "jpeg": "JPEG",
        "png": "PNG",
        "gif": "GIF",
        "bmp": "BMP",
        "tif": "TIFF",
        "tiff": "TIFF",
        "webp": "WEBP",
    }.get(path.suffix.lstrip(".").lower(), "JPEG")
    img.save(path, fmt, **kwargs)
    t = path.stat().st_mtime - age
    os.utime(path, (t, t))
    return path


def file_state(root: Path) -> dict[str, tuple[str, int, int]]:
    """(blake3, size, mtime_ns) of every file under root, for proving that reads change nothing."""
    import blake3

    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            st = p.stat()
            out[p.relative_to(root).as_posix()] = (
                blake3.blake3(p.read_bytes()).hexdigest(),
                st.st_size,
                st.st_mtime_ns,
            )
    return out


async def scalar(engine: AsyncEngine, sql: str, **params):
    async with engine.connect() as c:
        return (await c.execute(text(sql), params)).scalar()


async def rows(engine: AsyncEngine, sql: str, **params):
    async with engine.connect() as c:
        return (await c.execute(text(sql), params)).mappings().all()
