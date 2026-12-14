# Internal interfaces between `backend/core` and the job modules

Fixed for Phase 2. If one must change, report it to the main session instead of changing it alone.

**`backend.core.config.Settings`** (pydantic-settings, prefix `MM_`; never reads a file inside the repository):
`database_url: str`, `library_root: Path`, `library_writable: bool = False`, `data_dir: Path` (previews, map file, logs),
`first_year: int = 1997`, `last_year: int | None = None` (None: no upper limit), `scan_max_missing: int = 1000`.

**`backend.core.db`**: `make_engine(settings) -> AsyncEngine` (SQLAlchemy + asyncpg).

**`backend.core.migrate`**: `async def migrate(database_url: str) -> list[str]` applies `db/migrations/*.sql`, returns new versions.

**`backend.core.jobs`**
- `class JobContext`: `job_id: int`, `job_type: str`, `asset_id: int | None`, `payload: dict`, `settings: Settings`, `engine: AsyncEngine`;
  - `async def heartbeat(progress: dict | None = None) -> None`: raises `LeaseLost`. The runner also sends heartbeats by itself while a handler runs.
  - `def finish()`: async context manager that opens one transaction, calls `finish_job`, and yields the `AsyncConnection` on which the handler stores its results. Raises `LeaseLost` if the job is no longer ours. Every handler uses it exactly once.
- `class JobError(Exception)`: `(code: str, message: str, retry: bool = True)`. Messages may contain IDs but no file names.
- `Handler = Callable[[JobContext], Awaitable[None]]`
- Each module exposes `HANDLERS: dict[str, Handler]` in its `handlers.py`. The runner merges `backend.core.handlers`, `backend.sync.handlers` and later modules.

**Who handles what (Phase 2)**
- `backend/core`: `make_previews`
- `backend/sync`: `scan_library`, `extract_metadata`, `derive_tags`, `move_files`
- Types without a handler are not claimed.

**Library access**: reading goes through `backend.sync.library.open_readonly(settings, relative_path)`, which resolves the path, checks that it stays inside `library_root`, and opens it `rb`. `resolve(settings, relative_path) -> Path` is in the same module.
