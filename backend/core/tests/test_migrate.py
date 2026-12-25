import uuid

import asyncpg
import pytest
from sqlalchemy.engine import make_url

from backend.core.migrate import MigrationError, migrate
from backend.core.testing import ADMIN_URL


@pytest.fixture
async def scratch_url():
    try:
        admin = await asyncpg.connect(ADMIN_URL, timeout=5)
    except OSError:
        pytest.skip("test database is not reachable")
    name = f"mm_core_test_{uuid.uuid4().hex[:10]}"
    await admin.execute(f'CREATE DATABASE "{name}"')
    yield make_url(ADMIN_URL).set(database=name).render_as_string(hide_password=False)
    await admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
    await admin.close()


async def test_real_migrations_apply_once(database_url):
    assert await migrate(database_url) == []  # the fixture already applied them


async def test_rules(scratch_url, tmp_path):
    (tmp_path / "0001_a.sql").write_bytes(b"CREATE TABLE t (x text);\r\nINSERT INTO t VALUES (':a::text');\r\n")
    (tmp_path / "0003_c.sql").write_text("CREATE TABLE u (x int);")
    assert await migrate(scratch_url, tmp_path) == ["0001_a", "0003_c"]
    assert await migrate(scratch_url, tmp_path) == []

    conn = await asyncpg.connect(scratch_url.replace("+asyncpg", ""))
    assert await conn.fetchval("SELECT x FROM t") == ":a::text"  # sent raw, no parameters
    await conn.close()

    (tmp_path / "0002_b.sql").write_text("SELECT 1;")  # sorts before an applied file
    with pytest.raises(MigrationError, match="sorts before"):
        await migrate(scratch_url, tmp_path)
    (tmp_path / "0002_b.sql").unlink()

    (tmp_path / "0001_a.sql").write_text("-- changed")
    with pytest.raises(MigrationError, match="changed"):
        await migrate(scratch_url, tmp_path)
    (tmp_path / "0001_a.sql").write_bytes(b"CREATE TABLE t (x text);\nINSERT INTO t VALUES (':a::text');\n")
    assert await migrate(scratch_url, tmp_path) == []  # CRLF and LF have the same checksum

    (tmp_path / "0003_c.sql").unlink()
    with pytest.raises(MigrationError, match="missing"):
        await migrate(scratch_url, tmp_path)


async def test_failed_file_changes_nothing(scratch_url, tmp_path):
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE t (x int); SELECT 1/0;")
    with pytest.raises(asyncpg.PostgresError):
        await migrate(scratch_url, tmp_path)
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE t (x int);")
    assert await migrate(scratch_url, tmp_path) == ["0001_a"]


async def test_analyze_after_applied_migration(scratch_url, tmp_path):
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE t (x int); INSERT INTO t SELECT g FROM generate_series(1, 50) g;")
    conn = await asyncpg.connect(scratch_url.replace("+asyncpg", ""))
    try:
        assert await migrate(scratch_url, tmp_path) == ["0001_a"]
        assert await conn.fetchval("SELECT count(*) FROM pg_stats WHERE tablename = 't'") == 1
        await conn.execute("DELETE FROM pg_statistic WHERE starelid = 't'::regclass")
        assert await migrate(scratch_url, tmp_path) == []  # nothing applied: no ANALYZE
        assert await conn.fetchval("SELECT count(*) FROM pg_stats WHERE tablename = 't'") == 0
    finally:
        await conn.close()
