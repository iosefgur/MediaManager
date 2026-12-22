"""Source folders (docs/architecture.md, "Sources").

Comparing source paths (one function used by `createSource`, `updateSource` and
`browseServerFolders`), the folder browser, the availability probe, the start-up seeding of the
first source from `MM_LIBRARY_ROOT`, and the view of a source that the file helpers of
`backend/sync/library.py` take (`open_original`).

Everything that touches the disk here is blocking: callers run it with `run_limited`, a worker
thread with a time limit (a host that does not answer can block a Windows call for half a minute).
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import os
import re
import stat as stat_mod
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

log = logging.getLogger(__name__)

WINDOWS = os.name == "nt"
LIMIT_SECONDS = 10.0
PROBE_SECONDS = 3.0
MAX_ENTRIES = 2000
_KEY_FORM = re.compile(r"^(//[^/]+/[^/]+|[a-z]:)?(/[^/]+)*$")
_DRIVE_ROOT = re.compile(r"^[A-Za-z]:\\")


class SourcePathError(Exception):
    """`kind` is "invalid" (422) or "unavailable" (409 path_unavailable, `reason` says why)."""

    def __init__(self, kind: str, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.kind = kind
        self.reason = reason
        self.message = message or reason


async def run_limited[T](fn: Callable[..., T], *args: Any, seconds: float | None = None) -> T:
    """Run blocking `fn` in a worker thread; after `seconds` give up with reason `timeout`."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn, *args), seconds or LIMIT_SECONDS)
    except TimeoutError:
        raise SourcePathError("unavailable", "timeout", "the folder did not answer in time") from None


# ---------------------------------------------------------------- step 1: the text of a path


@dataclass(frozen=True)
class ParsedPath:
    text: str  # normalised, no trailing separator (a drive root keeps its backslash)
    host: str | None = None  # UNC host; share is None for `\\host` alone
    share: str | None = None


def parse_path(raw: str, *, windows: bool = WINDOWS, allow_host: bool = False) -> ParsedPath:
    """Accept only absolute paths (architecture.md, "Comparing source paths", step 1)."""

    def bad(why: str) -> SourcePathError:
        return SourcePathError("invalid", "invalid", why)

    if not isinstance(raw, str) or not raw.strip():
        raise bad("the path is empty")
    if any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise bad("the path has control characters")
    p = raw.strip()
    if windows:
        p = p.replace("/", "\\")
        low = p.lower()
        if low.startswith("\\\\?\\unc\\"):
            p = "\\\\" + p[8:]
        elif low.startswith("\\\\?\\"):
            p = p[4:]
        elif low.startswith("\\\\.\\") or low.startswith("\\\\?"):
            raise bad("device paths are not allowed")
        host = share = None
        if p.startswith("\\\\"):
            names = [x for x in p[2:].split("\\") if x != ""]
            if not names:
                raise bad("no host name")
            host, share = names[0], (names[1] if len(names) > 1 else None)
            if share is None and not allow_host:
                raise bad("a network path needs a share name: \\\\host\\share")
            out = "\\\\" + "\\".join(names)
        else:
            m = re.match(r"^([A-Za-z]):\\(.*)$", p)
            if not m:
                raise bad("the path must be absolute: X:\\folder or \\\\host\\share")
            names = [x for x in m.group(2).split("\\") if x != ""]
            out = f"{m.group(1)}:\\" + "\\".join(names)
        for name in names:
            if name in (".", ".."):
                raise bad("'.' and '..' are not allowed")
            if name[-1] in ". ":
                raise bad("a folder name ends with a dot or a space")
            if ":" in name or any(c in name for c in '<>"|?*'):
                raise bad("a folder name has characters Windows does not allow")
        return ParsedPath(out, host, share)
    if not p.startswith("/"):
        raise bad("the path must be absolute: /folder")
    names = [x for x in p.split("/") if x != ""]
    if any(n in (".", "..") for n in names):
        raise bad("'.' and '..' are not allowed")
    return ParsedPath("/" + "/".join(names))


def _strip_extended(p: str) -> str:
    if p.lower().startswith("\\\\?\\unc\\"):
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p


def _drive_type(letter_root: str) -> int:
    if not WINDOWS:
        return 0
    return int(ctypes.windll.kernel32.GetDriveTypeW(letter_root))  # type: ignore[attr-defined]


def _network_share(drive: str) -> str | None:
    """`Z:` -> `\\\\host\\share` with WNetGetConnectionW; None if it is not mapped."""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_ulong(1024)
        rc = ctypes.windll.mpr.WNetGetConnectionW(drive, buf, ctypes.byref(size))  # type: ignore[attr-defined]
        return buf.value if rc == 0 and buf.value else None
    except (OSError, AttributeError):
        return None


def _trim(p: str) -> str:
    """No trailing separator; a drive root (`D:\\`) and `/` keep theirs."""
    if WINDOWS:
        if _DRIVE_ROOT.fullmatch(p):
            return p
        return p.rstrip("\\")
    return p.rstrip("/") or "/"


def path_key(path: str, *, windows: bool = WINDOWS) -> str:
    """The key sources are compared by (architecture.md, step 4)."""
    if windows:
        k = unicodedata.normalize("NFC", path.replace("\\", "/")).casefold()
        if re.fullmatch(r"[a-z]:/?", k):
            return k[:2]
        return k.rstrip("/")
    k = unicodedata.normalize("NFC", path)
    return k.rstrip("/")


def contains(a_key: str, b_key: str) -> bool:
    """A contains B: B's key equals A's or starts with A's key and `/`."""
    return b_key == a_key or b_key.startswith(a_key + "/")


@dataclass(frozen=True)
class Canonical:
    path: str
    key: str


def canonicalise(raw: str, *, strict: bool = True) -> Canonical:
    """Steps 1 to 4. Blocking. `strict=False` accepts a folder that cannot be reached now (the
    first source at start-up, when the NAS may still be down)."""
    parsed = parse_path(raw)
    try:
        real = os.path.realpath(parsed.text, strict=strict)
    except FileNotFoundError:
        raise SourcePathError("unavailable", "not_found", "no such folder") from None
    except NotADirectoryError:
        raise SourcePathError("unavailable", "not_a_folder", "not a folder") from None
    except PermissionError:
        raise SourcePathError("unavailable", "access_denied", "the server may not read it") from None
    except OSError:
        raise SourcePathError("unavailable", "not_found", "the folder cannot be reached") from None
    if WINDOWS:
        real = _strip_extended(real)
        if _DRIVE_ROOT.match(real) and _drive_type(real[:3]) == 4:  # DRIVE_REMOTE
            share = _network_share(real[:2])
            if share:
                real = share + real[2:]
    if strict:
        try:
            if not os.path.isdir(real):
                raise SourcePathError("unavailable", "not_a_folder", "not a folder")
            with os.scandir(real) as it:
                next(it, None)
        except PermissionError:
            raise SourcePathError("unavailable", "access_denied", "the server may not read it") from None
        except NotADirectoryError:
            raise SourcePathError("unavailable", "not_a_folder", "not a folder") from None
        except OSError:
            raise SourcePathError("unavailable", "not_found", "the folder cannot be listed") from None
    path = _trim(real)
    key = path_key(path)
    if not _KEY_FORM.match(key):
        raise SourcePathError("invalid", "invalid", "this path cannot be used as a source")
    return Canonical(path, key)


def reserved_keys(settings: Any) -> list[str]:
    """Keys of the server's own data and output folders (step 7)."""
    keys = []
    for p in (getattr(settings, "data_dir", None), getattr(settings, "output_root", None)):
        if p:
            try:
                keys.append(path_key(_trim(_strip_extended(os.path.realpath(os.fspath(p))))))
            except OSError:
                continue
    return keys


def is_reserved(key: str, settings: Any) -> bool:
    """The folder is inside or contains the data or output folder."""
    return any(contains(r, key) or contains(key, r) for r in reserved_keys(settings))


def _chain(path: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    cur = path
    for _ in range(64):
        try:
            st = os.stat(cur)
        except OSError:
            break
        if st.st_ino:
            out.append((st.st_dev, st.st_ino))
        parent = os.path.dirname(cur.rstrip("\\/")) if not _DRIVE_ROOT.fullmatch(cur) else cur
        if not parent or parent == cur:
            break
        cur = parent
    return out


def same_place(new_path: str, others: list[tuple[int, str]]) -> tuple[str, int] | None:
    """Step 6, the second check: names a string cannot match. Compares st_dev and st_ino of the new
    folder and its parents with those of each source root and its parents. Returns
    ("equal" | "inside" | "contains", source id) or None. Blocking."""
    mine = _chain(new_path)
    if not mine:
        return None
    for sid, path in others:
        theirs = _chain(path)
        if not theirs:
            continue
        if mine[0] == theirs[0]:
            return "equal", sid
        if theirs[0] in mine[1:]:
            return "inside", sid
        if mine[0] in theirs[1:]:
            return "contains", sid
    return None


# ---------------------------------------------------------------- the folder browser


def _hidden_name(name: str) -> bool:
    return name[:1] in (".", "@", "#", "$")


def _is_folder_entry(entry: os.DirEntry[str]) -> bool:
    try:
        if not entry.is_dir():
            return False
        if WINDOWS:
            attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            if attrs & (stat_mod.FILE_ATTRIBUTE_HIDDEN | stat_mod.FILE_ATTRIBUTE_SYSTEM):  # type: ignore[attr-defined]
                return False
        return True
    except OSError:
        return False


def _drives() -> list[dict]:
    if not WINDOWS:
        return []
    mask = ctypes.windll.kernel32.GetLogicalDrives()  # type: ignore[attr-defined]
    out = []
    for i in range(26):
        if not mask & (1 << i):
            continue
        letter = chr(65 + i)
        root = f"{letter}:\\"
        kind = _drive_type(root)
        if kind in (2, 3):
            label = ""
            try:
                buf = ctypes.create_unicode_buffer(261)
                ok = ctypes.windll.kernel32.GetVolumeInformationW(  # type: ignore[attr-defined]
                    root, buf, 261, None, None, None, None, 0
                )
                label = buf.value if ok else ""
            except OSError:
                label = ""
            out.append({"name": f"{letter}: ({label})" if label else f"{letter}:", "path": root,
                        "kind": "drive"})
        elif kind == 4:
            share = _network_share(f"{letter}:")
            if share:
                out.append({"name": f"{letter}: ({share})", "path": share, "kind": "network_drive"})
    return out


def _host_shares(host: str) -> list[dict]:
    """The disk shares of `\\\\host` (NetShareEnum, level 1); `$` shares are left out."""
    if not WINDOWS:
        raise SourcePathError("unavailable", "not_found", "no network browsing here")

    class ShareInfo1(ctypes.Structure):
        _fields_ = [("name", ctypes.c_wchar_p), ("type", ctypes.c_ulong), ("remark", ctypes.c_wchar_p)]

    buf = ctypes.c_void_p()
    read, total = ctypes.c_ulong(), ctypes.c_ulong()
    rc = ctypes.windll.netapi32.NetShareEnum(  # type: ignore[attr-defined]
        ctypes.c_wchar_p("\\\\" + host), 1, ctypes.byref(buf), 0xFFFFFFFF,
        ctypes.byref(read), ctypes.byref(total), None,
    )
    if rc == 5:
        raise SourcePathError("unavailable", "access_denied", "the host does not list its shares")
    if rc != 0:
        raise SourcePathError("unavailable", "not_found", "the host cannot be reached")
    try:
        items = ctypes.cast(buf, ctypes.POINTER(ShareInfo1))
        out = []
        for i in range(read.value):
            s = items[i]
            if s.type & 0xFF == 0 and not s.name.endswith("$"):  # STYPE_DISKTREE
                out.append({"name": s.name, "path": f"\\\\{host}\\{s.name}", "kind": "share"})
        return out
    finally:
        ctypes.windll.netapi32.NetApiBufferFree(buf)  # type: ignore[attr-defined]


def _starting_points(settings: Any, source_paths: list[str]) -> list[dict]:
    if WINDOWS:
        out = _drives()
        have = {e["path"].lower() for e in out}
        for p in source_paths:  # the shares of the sources' hosts
            if p.startswith("\\\\"):
                parts = p[2:].split("\\")
                if len(parts) >= 2:
                    share = f"\\\\{parts[0]}\\{parts[1]}"
                    if share.lower() not in have:
                        have.add(share.lower())
                        out.append({"name": share, "path": share, "kind": "share"})
        return out
    roots = [r for r in (getattr(settings, "browse_roots", "") or "").split(os.pathsep) if r] or ["/"]
    return [{"name": r, "path": r, "kind": "folder"} for r in roots]


def _parent_of(path: str) -> str | None:
    if WINDOWS:
        if _DRIVE_ROOT.fullmatch(path):
            return None
        if path.startswith("\\\\"):
            parts = path[2:].split("\\")
            if len(parts) <= 2:
                return None
        head = path.rsplit("\\", 1)[0]
        return head + "\\" if re.fullmatch(r"[A-Za-z]:", head) else head
    if path == "/":
        return None
    return path.rsplit("/", 1)[0] or "/"


def list_folders(raw: str | None, settings: Any, source_paths: list[str]) -> dict:
    """What `browseServerFolders` shows before the database's sources are matched (blocking):
    {"path", "parent_path", "entries": [{name, path, kind}], "truncated"}."""
    if raw is None or raw == "":
        return {"path": None, "parent_path": None, "truncated": False,
                "entries": _starting_points(settings, source_paths)}
    parsed = parse_path(raw, allow_host=True)
    if WINDOWS and parsed.host is not None and parsed.share is None:
        shares = _host_shares(parsed.host)
        shares.sort(key=lambda e: e["name"].lower())
        return {"path": f"\\\\{parsed.host}", "parent_path": None, "entries": shares[:MAX_ENTRIES],
                "truncated": len(shares) > MAX_ENTRIES}
    canon = canonicalise(raw)
    entries: list[dict] = []
    truncated = False
    try:
        with os.scandir(canon.path) as it:
            for entry in it:
                if _hidden_name(entry.name) or not _is_folder_entry(entry):
                    continue
                if len(entries) >= MAX_ENTRIES:
                    truncated = True
                    break
                sep = "\\" if WINDOWS else "/"
                base = canon.path if canon.path.endswith(sep) else canon.path + sep
                entries.append({"name": entry.name, "path": base + entry.name, "kind": "folder"})
    except PermissionError:
        raise SourcePathError("unavailable", "access_denied", "the server may not read it") from None
    except OSError:
        raise SourcePathError("unavailable", "not_found", "the folder cannot be listed") from None
    entries.sort(key=lambda e: (e["name"].casefold(), e["name"]))
    return {"path": canon.path, "parent_path": _parent_of(canon.path), "entries": entries,
            "truncated": truncated}


# ---------------------------------------------------------------- availability


def probe(path: str) -> bool:
    """True if the folder can be listed (blocking)."""
    try:
        with os.scandir(path) as it:
            next(it, None)
        return True
    except OSError:
        return False


async def probe_limited(path: str | None) -> bool:
    if not path:
        return False
    try:
        return await asyncio.wait_for(asyncio.to_thread(probe, path), PROBE_SECONDS)
    except TimeoutError:
        return False


@dataclass(frozen=True)
class SourceRow:
    id: int
    name: str
    path: str | None
    path_key: str | None
    scope: str
    first_year: int | None
    output_dir: str
    removed_at: Any
    revision: int


_COLUMNS = "id, name, path, path_key, scope, first_year, output_dir, removed_at, revision"


async def load_source(conn: AsyncConnection, source_id: int, *, lock: bool = False) -> SourceRow | None:
    row = (
        await conn.execute(
            text(f"SELECT {_COLUMNS} FROM sources WHERE id = :i" + (" FOR UPDATE" if lock else "")),  # noqa: S608
            {"i": source_id},
        )
    ).first()
    return None if row is None else SourceRow(*row)


async def sources_in_use(conn: AsyncConnection) -> list[SourceRow]:
    rows = await conn.execute(
        text(f"SELECT {_COLUMNS} FROM sources WHERE removed_at IS NULL ORDER BY id")  # noqa: S608
    )
    return [SourceRow(*r) for r in rows]


# ---------------------------------------------------------------- start-up


async def seed_first_source(engine: AsyncEngine, settings: Any) -> None:
    """At start, if the first source has no path and MM_LIBRARY_ROOT is set, make the path canonical
    and store it (once). Afterwards MM_LIBRARY_ROOT is not used; if it differs, log one warning."""
    root = getattr(settings, "library_root", None)
    if not root:
        return
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT id, path, path_key FROM sources WHERE output_dir = '' FOR UPDATE")
            )
        ).first()
        if row is None:
            return
        try:
            try:
                canon = await run_limited(canonicalise, os.fspath(root))
            except SourcePathError as exc:
                if exc.kind != "unavailable":
                    raise
                canon = await run_limited(lambda: canonicalise(os.fspath(root), strict=False))
        except SourcePathError as exc:
            log.error("MM_LIBRARY_ROOT cannot be used as the first source (%s)", exc.reason)
            return
        if row.path is None:
            try:
                await conn.execute(
                    text("UPDATE sources SET path = :p, path_key = :k WHERE id = :i"),
                    {"p": canon.path, "k": canon.key, "i": row.id},
                )
            except Exception as exc:  # an overlap with another source in use, for example
                log.error("the first source cannot take MM_LIBRARY_ROOT (%s)", type(exc).__name__)
        elif row.path_key != canon.key:
            log.warning("MM_LIBRARY_ROOT differs from the path of the first source; the database wins")


# ---------------------------------------------------------------- reading files


def open_original(settings: Any, source_path: str | None, output_dir: str, root: str, relative_path: str):
    """Open a file of a source for reading ("rb") through the resolver of backend/sync (`open_file`,
    `(source, root, path)`). The one place of backend/core and backend/api that opens source files."""
    from backend.sync.library import open_file

    return open_file(settings, {"path": source_path, "output_dir": output_dir}, root, relative_path)


def original_path(settings: Any, source_path: str | None, output_dir: str, root: str, relative_path: str):
    """The absolute path of a source file for a program that needs a path (ffmpeg), after the same
    checks as `open_original` (inside the root, a regular file, readable). Returns a `Path`."""
    from pathlib import Path

    with open_original(settings, source_path, output_dir, root, relative_path) as f:
        return Path(os.fspath(f.name))
