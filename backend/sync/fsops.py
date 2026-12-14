"""Filesystem primitives for moves. None of them ever replaces an existing file."""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from collections.abc import Callable

AT_FDCWD = -100
RENAME_NOREPLACE = 1

# Tests set this to True to exercise the link-then-unlink path on any platform.
FORCE_LINK_FALLBACK = False

_UNSUPPORTED = {errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP}


def _renameat2(src: str, dst: str) -> bool:
    """True if renamed. Raises FileExistsError if dst exists. False if the kernel or filesystem lacks it."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.renameat2
    except (OSError, AttributeError):
        return False
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(AT_FDCWD, os.fsencode(src), AT_FDCWD, os.fsencode(dst), RENAME_NOREPLACE) == 0:
        return True
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        raise FileExistsError(err, os.strerror(err))
    if err in _UNSUPPORTED:
        return False
    raise OSError(err, os.strerror(err))


def rename_noreplace(src: str, dst: str, *, between: Callable[[], None] | None = None) -> None:
    """Rename `src` to `dst`, failing with FileExistsError if `dst` exists.

    Linux: renameat2(RENAME_NOREPLACE). If the filesystem does not support it: hard link then
    unlink (`link` fails if the target exists). `between` runs after the link and before the
    unlink, so tests can stop the process there. Windows: os.rename refuses to replace.
    """
    if os.name == "nt" and not FORCE_LINK_FALLBACK:
        os.rename(src, dst)
        return
    if not FORCE_LINK_FALLBACK and _renameat2(src, dst):
        return
    os.link(src, dst)
    if between is not None:
        between()
    try:
        os.unlink(src)
    except OSError:
        try:
            os.unlink(dst)  # undo the link so the file keeps one name
        except OSError:
            pass
        raise


def sync_dir(path: str) -> None:
    """Flush a directory entry to disk. Not possible on Windows; harmless there."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def names_in(directory: str) -> set[str]:
    """Exact names in a directory. Used instead of exists(), which can find the source itself."""
    try:
        return set(os.listdir(directory))
    except FileNotFoundError:
        return set()
