"""Pure helpers for names and paths: images, videos, folders to ignore, path keys."""

from __future__ import annotations

import re
import unicodedata

# Lower-case extensions without the dot. Images and videos are the two kinds of asset
# (docs/architecture.md "Videos"); everything else is ignored.
IMAGE_MIME: dict[str, str] = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "jfif": "image/jpeg",
    "mpo": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "psd": "image/vnd.adobe.photoshop",
    "tif": "image/tiff",
    "tiff": "image/tiff",
    "heic": "image/heic",
    "webp": "image/webp",
}

# Videos. `mpeg` is the same format as `mpg`. Not imported: camera side files (.thm, .lrv), .vob.
VIDEO_MIME: dict[str, str] = {
    "mp4": "video/mp4",
    "m4v": "video/x-m4v",
    "mov": "video/quicktime",
    "3gp": "video/3gpp",
    "avi": "video/x-msvideo",
    "mkv": "video/x-matroska",
    "mts": "video/mp2t",
    "m2ts": "video/mp2t",
    "wmv": "video/x-ms-wmv",
    "mpg": "video/mpeg",
    "mpeg": "video/mpeg",
}

# Temporary files this app writes while creating a file (`.mm-<operation id>.tmp`).
_TMP_RE = re.compile(r"^\.mm-.*\.tmp$", re.IGNORECASE)

# NAS housekeeping folders that hold generated thumbnails and recycle bins.
_IGNORED_DIRS = frozenset(
    {"@eadir", "@recycle", "#recycle", "$recycle.bin", "system volume information", ".@__thumb"}
)

ORIGINALS_DIR = "[originals]"


def extension(name: str) -> str:
    """Lower-case extension without the dot, or ''."""
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1:
        return ""
    return name[dot + 1 :].lower()


def is_ignored_file_name(name: str) -> bool:
    """Temp files, hidden files and macOS resource forks are never photos."""
    return name.startswith(".") or bool(_TMP_RE.match(name))


def is_image_name(name: str) -> bool:
    return not is_ignored_file_name(name) and extension(name) in IMAGE_MIME


def is_video_name(name: str) -> bool:
    return not is_ignored_file_name(name) and extension(name) in VIDEO_MIME


def is_media_name(name: str) -> bool:
    """A file the library imports: an image or a video."""
    return is_image_name(name) or is_video_name(name)


def mime_for(name: str) -> str:
    ext = extension(name)
    return IMAGE_MIME.get(ext) or VIDEO_MIME.get(ext) or "application/octet-stream"


def asset_type_for(name: str) -> str:
    """`assets.asset_type` of the asset that a file of this name creates. Fixed for the life of the
    asset (`assets_type_fixed`); a video MIME type goes with `video` and nothing else."""
    return "video" if extension(name) in VIDEO_MIME else "image"


def is_ignored_dir_name(name: str) -> bool:
    return name.startswith(".") or name.lower() in _IGNORED_DIRS or name.startswith("@")


def is_originals_dir(name: str) -> bool:
    return name.lower() == ORIGINALS_DIR


def valid_name(name: str) -> bool:
    """Mirror of mm_valid_name in the database: one path component, no control characters."""
    if not name or name in (".", "..") or len(name.encode("utf-8", "surrogatepass")) > 255:
        return False
    return not re.search(r"[/\\\x00-\x1f]", name)


def storable(name: str) -> bool:
    """A name PostgreSQL can store: valid, and encodable as UTF-8 (no lone surrogates)."""
    if not valid_name(name):
        return False
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def path_key(path: str) -> str:
    """Approximation of mm_path_key for in-memory grouping. The database stays the authority."""
    return unicodedata.normalize("NFC", path).lower()


def join(parent: str, name: str) -> str:
    return f"{parent}/{name}" if parent else name


def split(path: str) -> tuple[str, str]:
    """('2020/05', 'a.jpg') from '2020/05/a.jpg'; ('', 'a.jpg') for a top-level name."""
    head, _, tail = path.rpartition("/")
    return head, tail


def is_under(path: str, prefix: str) -> bool:
    """True if `path` is `prefix` itself or inside it. Plain string compare on exact names."""
    return not prefix or path == prefix or path.startswith(prefix + "/")


_SCOPE_NAME = re.compile(r"([0-9]{4})(?:-([0-9]{4}))?")


def scope_year(name: str) -> int | None:
    """The year a top-level folder name stands for in a source of year folders: `YYYY`, or the first
    year of `YYYY-YYYY` when the second is not earlier than the first; None for any other name.
    ASCII digits only. Mirrors `mm_scope_year` of the database (migration 0021), which stays the
    authority for what is shown; the scanner and the watcher use this to know what to read."""
    m = _SCOPE_NAME.fullmatch(name)
    if m is None:
        return None
    first = int(m.group(1))
    if m.group(2) is not None and int(m.group(2)) < first:
        return None
    return first


def year_folder(name: str, first_year: int, last_year: int | None = None) -> bool:
    """A top-level folder that is in scope: a year or a range of years (`scope_year`) whose first
    year is `first_year` or later (and, if given, not after `last_year`)."""
    y = scope_year(name)
    return y is not None and y >= first_year and (last_year is None or y <= last_year)


def is_range_name(name: str) -> bool:
    """`YYYY-YYYY` with the second year not earlier than the first: a folder of several years."""
    m = _SCOPE_NAME.fullmatch(name)
    return m is not None and m.group(2) is not None and scope_year(name) is not None


def is_year_name(name: str) -> bool:
    """Exactly four ASCII digits. Whether the year is plausible is decided where it is used."""
    return len(name) == 4 and name.isascii() and name.isdigit()


def year_index(folders: list[str]) -> int | None:
    """Index of the first folder (a path without its file name) whose name is a four-digit year or a
    range of years (`2002-2003`, see `is_range_name`).

    Dates and event tags read the path from this folder on, so the same rule serves a source that
    holds only year folders (the year is always the first folder, index 0) and one that holds
    everything (the year folder may be anywhere, or absent). Names are compared as they are.
    """
    for i, name in enumerate(folders):
        if is_year_name(name) or is_range_name(name):
            return i
    return None
