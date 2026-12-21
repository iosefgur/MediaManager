"""Command line: `python -m backend.core.cli migrate | create-admin | serve`."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import logging
import logging.handlers
import sys
import time

import asyncpg
import uvicorn
from sqlalchemy import text

from backend.core.config import Settings
from backend.core.db import asyncpg_dsn, make_engine
from backend.core.migrate import migrate
from backend.core.runner import JobRunner, load_handlers
from backend.core.scans import ScanConflict, start_scan
from backend.core.security import hash_password_sync
from backend.core.serialize import SCAN_COLUMNS


def _setup_logging(settings: Settings) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    log_dir = settings.data_dir / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(log_dir / "app.log", maxBytes=5_000_000, backupCount=3)
        )
    except OSError:
        pass  # the console still works
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)  # statements hold data
    for name in ("pyvips", "pyvips.voperation"):  # libvips detail: dozens of lines per image
        logging.getLogger(name).setLevel(logging.WARNING)


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if first != getpass.getpass("Repeat the password: "):
        raise SystemExit("The passwords differ.")
    return first


async def _create_admin(settings: Settings, username: str, display_name: str, password: str) -> None:
    conn = await asyncpg.connect(asyncpg_dsn(settings.database_url))
    try:
        await conn.execute(
            "INSERT INTO users (username, display_name, password_hash, role)"
            " VALUES ($1, $2, $3, 'admin')",
            username,
            display_name,
            hash_password_sync(password),
        )
    except asyncpg.UniqueViolationError:
        raise SystemExit("That user name is taken, or an active admin already exists.") from None
    finally:
        await conn.close()


SCAN_JOB_TYPES = ("scan_library", "extract_metadata", "derive_tags", "make_previews")


async def _scan_and_wait(settings: Settings) -> None:
    """One whole-library scan, then its follow-up jobs, until none remain. Prints counts only."""
    start = time.monotonic()
    engine = make_engine(settings)
    handlers = {t: h for t, h in load_handlers().items() if t in SCAN_JOB_TYPES}
    runner = JobRunner(settings, engine, handlers)
    try:
        async with engine.begin() as conn:
            try:
                scan_id = (await start_scan(conn, None, False, None))["id"]
            except ScanConflict:
                raise SystemExit("A scan job is already queued or running.") from None
        task = asyncio.create_task(runner.run())
        while True:
            await asyncio.sleep(1)
            async with engine.connect() as conn:
                open_jobs = (
                    await conn.execute(
                        text(
                            "SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')"
                            " AND job_type = ANY(CAST(:t AS text[]))"
                        ),
                        {"t": list(SCAN_JOB_TYPES)},
                    )
                ).scalar_one()
            if open_jobs == 0 or task.done():
                break
        runner.stop()
        await task
        async with engine.connect() as conn:
            scan = (
                await conn.execute(
                    text(f"SELECT {SCAN_COLUMNS} FROM scan_runs WHERE id = :i"), {"i": scan_id}
                )
            ).mappings().one()
            jobs = (
                await conn.execute(
                    text(
                        "SELECT job_type, status, count(*) AS n FROM jobs"
                        " WHERE job_type = ANY(CAST(:t AS text[])) AND finished_at >= :since"
                        " GROUP BY 1, 2 ORDER BY 1, 2"
                    ),
                    {"t": list(SCAN_JOB_TYPES), "since": scan["started_at"]},
                )
            ).all()
    finally:
        await engine.dispose()
    print(f"scan {scan['status']}" + "".join(f" {k}={scan[k]}" for k in scan if k.startswith("files_")))
    for job_type, status, n in jobs:
        print(f"jobs {job_type} {status}: {n}")
    print(f"took {time.monotonic() - start:.1f} s")


REQUEUE_BATCH = 500
_PREVIEW_CANDIDATES = """
    SELECT a.id FROM assets a
    WHERE a.previews_at IS NULL
      AND (SELECT j.status || ':' || coalesce(j.error_code, '') FROM jobs j
           WHERE j.job_type = 'make_previews' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1)
          IN ('failed:file_missing', 'failed:library_unavailable')
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# Finished jobs are deleted after 7 days (runner.py), so "no job row" does not mean "never
# processed" and an old failure row does not mean "still broken". Each query checks the result.
_METADATA_CANDIDATES = """
    SELECT a.id FROM assets a
    WHERE (SELECT j.status || ':' || coalesce(j.error_code, '') FROM jobs j
           WHERE j.job_type = 'extract_metadata' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1)
          = 'failed:unreadable'
      AND NOT coalesce(a.metadata_at > (SELECT j.finished_at FROM jobs j
           WHERE j.job_type = 'extract_metadata' AND j.asset_id = a.id ORDER BY j.id DESC LIMIT 1), false)
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND f.missing_since IS NULL)
      AND a.id > :after ORDER BY a.id LIMIT :n"""
# AI jobs: visible, previews exist, no job row, and no result row. A photo without faces leaves
# no result, and the three AI jobs are always queued together (make_previews, queue_visible_jobs),
# so an embedding shows that the photo went through the AI worker.
_AI_BASE = """
    SELECT a.id FROM assets a
    WHERE a.previews_at IS NOT NULL
      AND EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND NOT f.in_originals)
      AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.asset_id = a.id AND j.job_type = :jt)
      {result}
      AND a.id > :after ORDER BY a.id LIMIT :n"""
_EMBEDDED = "AND NOT EXISTS (SELECT 1 FROM asset_embeddings e WHERE e.asset_id = a.id)"
_AI_CANDIDATES = {
    "embed_image": _AI_BASE.format(result=_EMBEDDED),
    "describe_image": _AI_BASE.format(
        result="AND NOT EXISTS (SELECT 1 FROM asset_descriptions d WHERE d.asset_id = a.id AND d.source = 'ai')"
    ),
    "detect_faces": _AI_BASE.format(
        result="AND NOT EXISTS (SELECT 1 FROM faces x WHERE x.asset_id = a.id) " + _EMBEDDED
    ),
}


async def _requeue(settings: Settings, dry_run: bool) -> dict[str, int]:
    """Queue the missing previews and AI jobs. Touches the database only, never the files."""
    from backend.core.handlers import AI_JOBS
    from backend.core.jobs import enqueue

    counts: dict[str, int] = {}
    plans = [("make_previews", _PREVIEW_CANDIDATES, {}), ("extract_metadata", _METADATA_CANDIDATES, {})] + [
        (jt, _AI_CANDIDATES[jt], {"jt": jt}) for jt in AI_JOBS
    ]
    engine = make_engine(settings)
    try:
        for job_type, sql, extra in plans:
            total, after = 0, 0
            while True:
                async with engine.begin() as conn:
                    ids = (
                        await conn.execute(
                            text(sql), {"after": after, "n": REQUEUE_BATCH, **extra}
                        )
                    ).scalars().all()
                    if not ids:
                        break
                    if not dry_run:
                        for asset_id in ids:
                            await enqueue(conn, job_type, f"asset:{asset_id}", asset_id)
                total += len(ids)
                after = ids[-1]
            counts[job_type] = total
    finally:
        await engine.dispose()
    return counts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m backend.core.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="apply new database migrations")
    admin = sub.add_parser("create-admin", help="create the admin account")
    admin.add_argument("--username", required=True)
    admin.add_argument("--display-name")
    admin.add_argument(
        "--password-stdin", action="store_true", help="read the password from the first line of stdin"
    )
    scan = sub.add_parser("scan", help="scan the whole library once")
    scan.add_argument("--wait", action="store_true", required=True, help="and process the follow-up jobs")
    scan.add_argument("--ai-jobs", action="store_true", help="also queue AI jobs after previews")
    requeue = sub.add_parser("requeue", help="queue missing previews and AI jobs (database only)")
    requeue.add_argument("--dry-run", action="store_true", help="only print the counts")
    serve = sub.add_parser("serve", help="run the API, the job runner and the scan schedule")
    serve.add_argument("--no-migrate", action="store_true")
    args = parser.parse_args(argv)

    settings = Settings()  # type: ignore[call-arg]  # read from MM_* variables
    _setup_logging(settings)
    if args.command == "migrate":
        done = asyncio.run(migrate(settings.database_url))
        print("applied:", ", ".join(done) if done else "nothing to do")
    elif args.command == "create-admin":
        password = _read_password(args.password_stdin)
        if len(password) < 10 or len(password) > 200:
            raise SystemExit("The password needs 10 to 200 characters.")
        asyncio.run(
            _create_admin(settings, args.username, args.display_name or args.username, password)
        )
        print("admin created")
    elif args.command == "scan":
        local = settings.model_copy(update={"enqueue_ai_jobs": args.ai_jobs})
        asyncio.run(_scan_and_wait(local))
    elif args.command == "requeue":
        for job_type, n in asyncio.run(_requeue(settings, args.dry_run)).items():
            print(f"{'would queue' if args.dry_run else 'queued'} {job_type}: {n}")
    else:
        if not args.no_migrate:
            asyncio.run(migrate(settings.database_url))
        from backend.api.app import create_app

        uvicorn.run(
            create_app(settings),
            host=settings.host,
            port=settings.port,
            log_config=None,
            access_log=False,  # URLs stay out of the logs
            ws_ping_interval=30,
            ws_ping_timeout=60,  # two missed pongs
            timeout_graceful_shutdown=15,
        )


if __name__ == "__main__":
    main()
