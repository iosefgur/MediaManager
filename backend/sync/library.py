"""The only door to the files on disk.

Every file belongs to one source (a source folder, docs/architecture.md "Sources") and to one root
of it: `library` (the source folder, read-only) or `local` (the app's own files for the source,
`<output root>/<output_dir>/files`). `resolve_in` and `open_file` take `(source, root, relative_path)`.
`resolve` turns a stored relative path into an absolute one and refuses anything that would leave
the root, including through symbolic links and junctions. `open_readonly` opens originals for
reading only ("rb"); nothing else in this package opens an original in another mode.

`resolve(settings, rel)` and `open_readonly(settings, rel)` are the single-root form: the root is
`settings.library_root`. New code names the source.
"""

from __future__ import annotations

import os
import re
import stat as stat_mod
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

_WINDOWS = os.name == "nt"
_WIN_RESERVED = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


class SettingsLike(Protocol):
    library_root: Path


class _RootView:
    """Settings as the helpers below see them for another root: only `library_root` differs."""

    def __init__(self, root_dir: Path) -> None:
        self.library_root = root_dir


class SourceView:
    """The settings of the process with `library_root` pointing at one source's folder.

    Everything else (`library_writable`, `scan_max_missing`, `enqueue_ai_jobs`, ...) is read from the
    real settings, so code written for one library works on any source when it is given this.
    """

    def __init__(self, settings: Any, root_dir: Path) -> None:
        self._settings = settings
        self.library_root = root_dir

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._settings, name)


@dataclass(frozen=True)
class SourceInfo:
    """One `sources` row, as far as this package needs it."""

    id: int
    name: str
    path: str | None  # NULL until the server fills it from MM_LIBRARY_ROOT (first source only)
    scope: str  # everything | year_folders
    first_year: int | None
    output_dir: str  # '' or 'sources/<id>', relative to the output root
    removed: bool = False

    @staticmethod
    def of(row: Any) -> SourceInfo:
        """From a row or mapping with at least `id`, `path` and `output_dir`; the rest has defaults."""
        m = row if isinstance(row, Mapping) else getattr(row, "_mapping", None)
        get = m.get if m is not None else (lambda k, d=None: getattr(row, k, d))
        removed = get("removed", None)
        if removed is None:
            removed = get("removed_at", None) is not None
        return SourceInfo(
            id=get("id"),
            name=get("name", "") or "",
            path=get("path"),
            scope=get("scope", "year_folders" if get("first_year") is not None else "everything"),
            first_year=get("first_year"),
            output_dir=get("output_dir", "") or "",
            removed=bool(removed),
        )

    @property
    def year_folders(self) -> bool:
        return self.scope == "year_folders"


_SOURCE_COLUMNS = "id, name, path, scope, first_year, output_dir, removed_at"


async def load_source(conn: AsyncConnection, source_id: int) -> SourceInfo | None:
    row = (
        (await conn.execute(text(f"SELECT {_SOURCE_COLUMNS} FROM sources WHERE id = :i"), {"i": source_id}))  # noqa: S608
        .mappings()
        .first()
    )
    return SourceInfo.of(row) if row is not None else None


async def load_sources(conn: AsyncConnection, *, in_use_only: bool = True) -> list[SourceInfo]:
    """Sources in ID order; by default only those in use (not removed) that have a path."""
    where = "WHERE removed_at IS NULL AND path IS NOT NULL" if in_use_only else ""
    sql = f"SELECT {_SOURCE_COLUMNS} FROM sources {where} ORDER BY id"  # noqa: S608
    rows = (await conn.execute(text(sql))).mappings().all()
    return [SourceInfo.of(r) for r in rows]


_OUTPUT_DIR = re.compile(r"^(?:|sources/[1-9][0-9]*)$")


def output_base(settings: Any, source: Any) -> Path:
    """`<output root>/<output_dir>`: where the app's own files of the source go. Raises OSError if
    the output root is not set or `output_dir` is not one of the two forms the database allows."""
    base = getattr(settings, "output_root", None)
    if base is None:
        raise OSError("the output root is not set")
    out = _attr(source, "output_dir") or ""
    if not _OUTPUT_DIR.match(out):
        raise OSError("bad output folder")
    return Path(base) / out if out else Path(base)


def _attr(source: Any, name: str) -> Any:
    if isinstance(source, Mapping):
        return source.get(name)
    return getattr(source, name, None)


def root_dir(settings: Any, source: Any, root: str) -> Path:
    """The folder of one root of one source: `library` is the source folder, `local` is `files/`
    in the source's output tree. Raises OSError if it is not known (no path, no output root)."""
    if root == "library":
        path = _attr(source, "path")
        if not path:
            raise OSError("the source has no path")
        return Path(path)
    if root == "local":
        return output_base(settings, source) / "files"
    raise OSError("unknown root")


def view_for(settings: Any, source: Any, root: str = "library") -> SourceView:
    """Settings whose `library_root` is the folder of `root` of `source`."""
    return SourceView(settings, root_dir(settings, source, root))


def resolve_in(settings: Any, source: Any, root: str, relative_path: str) -> Path:
    """The one resolver: `(source, root, relative_path)` to an absolute path that stays inside that
    root of that source. The file need not exist. Never opens or writes anything."""
    return resolve(view_for(settings, source, root), relative_path)


class LibraryReadOnly(PermissionError):
    """A write to the library root of a source was asked for while `library_writable` is false."""


def resolve_for_write(settings: Any, source: Any, root: str, relative_path: str) -> Path:
    """`resolve_in` for a path that is about to be written. Writes to the library root are refused
    unless `library_writable` is true, so a bug cannot write to the NAS. The `files` folder of a
    source's output tree is made if it does not exist yet."""
    if root == "library" and not getattr(settings, "library_writable", False):
        raise LibraryReadOnly("the library is read-only")
    if root == "local":  # the app's own tree: made on first use (the folder only, never a file)
        root_dir(settings, source, root).mkdir(parents=True, exist_ok=True)
    return resolve_in(settings, source, root, relative_path)


def open_file(settings: Any, source: Any, root: str, relative_path: str) -> BinaryIO:
    """Open a file of a source for reading ("rb"), in either root."""
    return open_readonly(view_for(settings, source, root), relative_path)


def sidecar_path(settings: Any, source: Any, root: str, relative_path: str) -> Path:
    """Where the `.xmp` sidecar of a file goes (docs/architecture.md "Sidecar target").

    A library file's sidecar is beside it when `library_writable` is true, otherwise mirrored in
    `<output root>/<output_dir>/sidecars/<relative path>.xmp`; a local file's is beside it in
    `files/`. Does not create anything; the caller makes the folder when it writes.
    """
    name = relative_path + ".xmp"
    if root == "library" and not getattr(settings, "library_writable", False):
        base = output_base(settings, source) / "sidecars"
        _check_components(name)
        candidate = Path(os.path.normpath(base / Path(*name.split("/"))))
        if not _inside(str(base), str(candidate)):
            raise PathOutsideLibrary("path leaves the sidecar tree")
        return candidate
    return resolve_in(settings, source, root, name)


def settings_for_root(settings: object, root: str, source: Any = None) -> SettingsLike:
    """The settings to use for files of `root` ('library', or 'local' = `<output_root>/files`).

    Every helper of this package reads `settings.library_root`; for the local root they get a view
    whose root is the output folder's `files` tree. Without `source` the single-root form is used:
    the library is `settings.library_root` and `files/` is directly under the output root. With a
    source (a `SourceInfo` or a row), the roots are that source's. Raises OSError if the output
    root is not set, or the source has no path.
    """
    if source is not None:
        return view_for(settings, source, root)
    if root == "library":
        return settings  # type: ignore[return-value]
    base = getattr(settings, "output_root", None)
    if base is None:
        raise OSError("the output root is not set")
    return _RootView(Path(base) / "files")


class PathOutsideLibrary(ValueError):
    """The path is absolute, climbs out of the root, or reaches outside through a link."""


def _norm(p: str) -> str:
    return os.path.normcase(p)


def _check_components(relative_path: str) -> list[str]:
    if not isinstance(relative_path, str) or relative_path == "":
        raise PathOutsideLibrary("empty path")
    if "\x00" in relative_path:
        raise PathOutsideLibrary("NUL in path")
    if relative_path.startswith(("/", "\\")) or (len(relative_path) > 1 and relative_path[1] == ":"):
        raise PathOutsideLibrary("absolute path")
    parts = relative_path.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise PathOutsideLibrary("empty or dot segment")
        if "\\" in part:
            raise PathOutsideLibrary("backslash in segment")
        if _WINDOWS:
            # ':' would select an alternate data stream; trailing dots and spaces are dropped by
            # Windows, so the name would point at a different file; device names open devices.
            if ":" in part or part[-1] in ". " or part.split(".")[0].rstrip().lower() in _WIN_RESERVED:
                raise PathOutsideLibrary("name not allowed on Windows")
    return parts


def _inside(root: str, path: str) -> bool:
    nroot, npath = _norm(root), _norm(path)
    return npath == nroot or npath.startswith(nroot.rstrip("\\/") + os.sep)


def real_root(settings: SettingsLike) -> str:
    """The library root with every link resolved. Raises OSError if it cannot be reached."""
    root = os.path.realpath(os.fspath(settings.library_root), strict=True)
    if not os.path.isdir(root):
        raise NotADirectoryError("library root is not a directory")
    return root


def resolve(settings: SettingsLike, relative_path: str) -> Path:
    """Absolute path of `relative_path` inside the library, links resolved.

    Raises PathOutsideLibrary for absolute paths, `..`, and any path whose real location (after
    following symbolic links and junctions in existing parts) is outside the root. The file itself
    need not exist, so the same check serves destinations of moves.
    """
    parts = _check_components(relative_path)
    root = real_root(settings)
    candidate = os.path.join(root, *parts)
    # Resolves existing links; a missing tail is kept as written.
    real = os.path.realpath(candidate)
    if not _inside(root, real):
        raise PathOutsideLibrary("path leaves the library")
    return Path(real)


def open_readonly(settings: SettingsLike, relative_path: str) -> BinaryIO:
    """Open an original for reading. The only way this package reads library files."""
    path = resolve(settings, relative_path)
    f = open(path, "rb")  # noqa: SIM115 - ownership passes to the caller
    try:
        # The path may have been swapped for a link between the check and the open.
        if not os.path.samestat(os.fstat(f.fileno()), os.stat(path)):
            raise PathOutsideLibrary("file changed while opening")
        if not stat_mod.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise PathOutsideLibrary("not a regular file")
    except BaseException:
        f.close()
        raise
    return f


def is_link_or_reparse(entry: os.DirEntry[str]) -> bool:
    """Symbolic links and Windows junctions are not followed by the scanner."""
    try:
        if entry.is_symlink():
            return True
        is_junction = getattr(entry, "is_junction", None)
        return bool(is_junction()) if is_junction else False
    except OSError:
        return True
