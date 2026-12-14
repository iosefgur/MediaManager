"""The only door to the library on disk.

`resolve` turns a stored relative path into an absolute one and refuses anything that would leave
the library root, including through symbolic links and junctions. `open_readonly` opens originals
for reading only ("rb"); nothing else in this package opens an original in another mode.
"""

from __future__ import annotations

import os
import stat as stat_mod
from pathlib import Path
from typing import BinaryIO, Protocol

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


def settings_for_root(settings: object, root: str) -> SettingsLike:
    """The settings to use for files of `root` ('library', or 'local' = `<output_root>/files`).

    Every helper of this package reads `settings.library_root`; for the local root they get a view
    whose root is the output folder's `files` tree. Raises OSError if the output root is not set.
    """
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
    nroot, nreal = _norm(root), _norm(real)
    if nreal != nroot and not nreal.startswith(nroot.rstrip("\\/") + os.sep):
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
