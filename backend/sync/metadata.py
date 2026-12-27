# ruff: noqa: E501
"""Read dimensions, camera data, dates and GPS from an original, and store them as claims.

Nothing here trusts the file. Every field is read inside its own try block, implausible values
become "unknown" (no claim), and a damaged image still yields whatever could be read. Originals
are opened read-only through `backend.sync.library`.
"""

from __future__ import annotations

import logging
import math
import re
import xml.etree.ElementTree as ET
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, BinaryIO

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .paths import ORIGINALS_DIR, is_range_name, year_index

log = logging.getLogger("mm.sync.metadata")

MIN_YEAR = 1990  # earlier dates are cameras that lost their clock
MAX_XMP_BYTES = 1024 * 1024
MAX_EXIF_BYTES = 4 * 1024 * 1024

_MIME_BY_FORMAT = {
    "JPEG": "image/jpeg",
    "MPO": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
    "WEBP": "image/webp",
    "PSD": "image/vnd.adobe.photoshop",
    "HEIF": "image/heic",
}


@dataclass(frozen=True)
class DateClaim:
    source: str  # exif | video_tags | xmp | file_name | folder
    taken_at: datetime
    precision: str  # year | month | day | minute | second
    utc_offset_minutes: int | None = None


@dataclass(frozen=True)
class LocationClaim:
    source: str  # exif_gps | video_gps | xmp
    lat: float
    lon: float


@dataclass
class Metadata:
    width: int | None = None
    height: int | None = None
    orientation: int = 1
    mime_type: str | None = None
    camera_make: str | None = None
    camera_model: str | None = None
    lens_model: str | None = None
    iso: int | None = None
    f_number: float | None = None
    exposure_seconds: float | None = None
    focal_length_mm: float | None = None
    duration_ms: int | None = None  # videos only (ffprobe)
    video_codec: str | None = None
    audio_codec: str | None = None
    dates: list[DateClaim] = field(default_factory=list)
    locations: list[LocationClaim] = field(default_factory=list)
    readable: bool = False  # False: the image could not be opened at all


# ---------------------------------------------------------------- dates


_EXIF_DT = re.compile(r"^\s*(\d{4})[:\-/.](\d{2})[:\-/.](\d{2})(?:[ T]+(\d{2}):(\d{2})(?::(\d{2}))?)?")


def _make(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> datetime | None:
    try:
        return datetime(y, mo, d, h, mi, s)
    except ValueError:
        return None


def parse_exif_datetime(value: Any) -> tuple[datetime, str] | None:
    """('2020:05:17 14:22:11') -> (datetime, precision). None for zero or malformed dates."""
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    if not isinstance(value, str):
        return None
    m = _EXIF_DT.match(value.replace("\x00", ""))
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    if int(y) == 0 or int(mo) == 0 or int(d) == 0:
        return None
    if h is None:
        dt = _make(int(y), int(mo), int(d))
        return (dt, "day") if dt else None
    dt = _make(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
    if dt is None:
        return None
    return (dt, "second" if s is not None else "minute")


def parse_xmp_datetime(value: str) -> tuple[datetime, str, int | None] | None:
    """ISO 8601 as XMP writes it: 2020, 2020-05, 2020-05-17, 2020-05-17T14:22[:11[.fff]][Z|+hh:mm]."""
    m = re.match(
        r"^\s*(\d{4})(?:-(\d{2})(?:-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,]\d+)?)?"
        r"(Z|[+-]\d{2}:?\d{2})?)?)?)?\s*$",
        value,
    )
    if not m:
        return None
    y, mo, d, h, mi, s, tz = m.groups()
    if int(y) == 0:
        return None
    if mo is None:
        dt, prec = _make(int(y), 1, 1), "year"
    elif d is None:
        dt, prec = (_make(int(y), int(mo), 1), "month")
    elif h is None:
        dt, prec = (_make(int(y), int(mo), int(d)), "day")
    else:
        dt = _make(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
        prec = "second" if s is not None else "minute"
    if dt is None:
        return None
    offset = None
    if tz == "Z":
        offset = 0
    elif tz:
        sign = -1 if tz[0] == "-" else 1
        digits = tz[1:].replace(":", "")
        offset = sign * (int(digits[:2]) * 60 + int(digits[2:4]))
    return dt, prec, offset


def parse_offset(value: Any) -> int | None:
    """'+02:00' (EXIF OffsetTimeOriginal) in minutes."""
    if isinstance(value, bytes):
        value = value.decode("ascii", "ignore")
    if not isinstance(value, str):
        return None
    m = re.match(r"^\s*([+-])(\d{2}):?(\d{2})\s*\x00?$", value)
    if not m:
        return None
    minutes = (1 if m.group(1) == "+" else -1) * (int(m.group(2)) * 60 + int(m.group(3)))
    return minutes if -840 <= minutes <= 840 else None


def plausible(dt: datetime, now: datetime) -> bool:
    return MIN_YEAR <= dt.year and dt <= now + timedelta(days=1)


def looks_like_clock_reset(dt: datetime, folder_year: int | None) -> bool:
    """1 January shortly after midnight, in a year other than the folder's: a camera that lost its clock."""
    # The year after the folder is New Year's night; after_folder_period decides if it is too late.
    return (
        folder_year is not None
        and dt.year not in (folder_year, folder_year + 1)
        and dt.month == 1
        and dt.day == 1
        and dt.hour == 0
    )


def folder_year_of(relative_path: str) -> int | None:
    """The year of the first four-digit folder of a path (the file name is not a folder). In a
    source of year folders that is always the first folder. A range folder (`2002-2003`) stands for
    several years and gives none: None."""
    folders = relative_path.split("/")[:-1]
    i = year_index(folders)
    if i is None or is_range_name(folders[i]):
        return None
    return int(folders[i])


_NAME_DATE = re.compile(
    r"(?<!\d)((?:19[89]\d|20[0-4]\d))[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[ _T\-.]?(?:at[ _])?([01]\d|2[0-3])[-_.:]?([0-5]\d)(?:[-_.:]?([0-5]\d)(?:\d{3})?)?)?(?!\d)"
)


def date_from_file_name(name: str) -> tuple[datetime, str] | None:
    """IMG_20200517_142211.jpg, 2020-05-17 14.22.11.jpg, PXL_20200517_142211123.jpg ..."""
    stem = name.rsplit(".", 1)[0]
    m = _NAME_DATE.search(stem)
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    if h is None:
        dt = _make(int(y), int(mo), int(d))
        return (dt, "day") if dt else None
    dt = _make(int(y), int(mo), int(d), int(h), int(mi), int(s or 0))
    if dt is None:
        return None
    return (dt, "second" if s is not None else "minute")


_DIR_ISO = re.compile(r"^(\d{4})[-_. ](\d{1,2})(?:[-_. ](\d{1,2}))?(?!\d)")
_DIR_DMY = re.compile(r"^(\d{1,2})[-_.](\d{1,2})[-_.](\d{4})(?!\d)")


def date_from_folders(relative_path: str, now: datetime) -> tuple[datetime, str] | None:
    """From Year/Month/Day folders, or folder names that start with a date."""
    comps = [c for c in relative_path.split("/")[:-1] if c.lower() != ORIGINALS_DIR]
    if not comps:
        return None
    # The Year/Month/Day rule starts at the first folder named with a year. Above it nothing counts.
    # Without a year folder (a source that holds everything) every folder may carry a date in its name.
    yi = year_index(comps)
    best: tuple[datetime, str] | None = None
    # A folder name that starts with a full date wins; the deepest such folder is used.
    for comp in comps[0 if yi is None else yi + 1 :]:
        m = _DIR_DMY.match(comp)
        if m:
            dt = _make(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            if dt and plausible(dt, now):
                best = (dt, "day")
                continue
        m = _DIR_ISO.match(comp)
        if m:
            y, mo, d = int(m.group(1)), int(m.group(2)), m.group(3)
            if 1 <= mo <= 12 and MIN_YEAR <= y:
                dt = _make(y, mo, int(d)) if d else _make(y, mo, 1)
                if dt and plausible(dt, now):
                    best = (dt, "day" if d else "month")
    if best:
        return best
    if yi is None or is_range_name(comps[yi]):
        return None  # no year, or several: the folders below say no month or day
    year = int(comps[yi])
    if year < MIN_YEAR:
        return None
    comps = comps[yi:]
    month = day = None
    if len(comps) > 1 and re.fullmatch(r"\d{1,2}", comps[1]) and 1 <= int(comps[1]) <= 12:
        month = int(comps[1])
        if len(comps) > 2 and re.fullmatch(r"\d{1,2}", comps[2]):
            d = int(comps[2])
            if 1 <= d <= monthrange(year, month)[1]:
                day = d
    if month is None:
        return datetime(year, 1, 1), "year"
    if day is None:
        return datetime(year, month, 1), "month"
    return datetime(year, month, day), "day"


# ---------------------------------------------------------------- GPS


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return f if math.isfinite(f) else None


def _dms(values: Any, ref: Any) -> float | None:
    try:
        parts = [_num(v) for v in values]
    except TypeError:
        return None
    if len(parts) != 3 or any(p is None for p in parts):
        return None
    deg, minutes, seconds = parts  # type: ignore[misc]
    if minutes >= 60 or seconds >= 60 or deg < 0 or minutes < 0 or seconds < 0:
        return None
    value = deg + minutes / 60 + seconds / 3600
    if isinstance(ref, bytes):
        ref = ref.decode("ascii", "ignore")
    ref = (ref or "").strip("\x00 ").upper()
    if ref in ("S", "W"):
        value = -value
    elif ref not in ("N", "E"):
        return None
    return value


def valid_position(lat: float | None, lon: float | None) -> bool:
    if lat is None or lon is None or not (math.isfinite(lat) and math.isfinite(lon)):
        return False
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    return not (lat == 0 and lon == 0)  # cameras write 0,0 (or an empty block) without a fix


def parse_gps_ifd(gps: dict[int, Any]) -> tuple[float, float] | None:
    """EXIF GPS block to (lat, lon); None for empty, void or implausible blocks."""
    if not gps:
        return None
    status = gps.get(9)
    if isinstance(status, bytes):
        status = status.decode("ascii", "ignore")
    if isinstance(status, str) and status.strip("\x00 ").upper() == "V":
        return None  # measurement void
    lat = _dms(gps.get(2), gps.get(1)) if 2 in gps and 1 in gps else None
    lon = _dms(gps.get(4), gps.get(3)) if 4 in gps and 3 in gps else None
    return (lat, lon) if valid_position(lat, lon) else None  # type: ignore[return-value]


def _xmp_gps_coordinate(value: str) -> float | None:
    """'35,40.5N' or '35,40,30N' or '35.675N'."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)(?:,(\d+(?:\.\d+)?))?(?:,(\d+(?:\.\d+)?))?\s*([NSEW])\s*$", value)
    if not m:
        return None
    deg = float(m.group(1))
    if m.group(3) is not None:
        v = deg + float(m.group(2)) / 60 + float(m.group(3)) / 3600
    elif m.group(2) is not None:
        v = deg + float(m.group(2)) / 60
    else:
        v = deg
    return -v if m.group(4) in "SW" else v


# ---------------------------------------------------------------- XMP

NS_EXIF = "http://ns.adobe.com/exif/1.0/"
NS_XMP = "http://ns.adobe.com/xap/1.0/"
NS_PS = "http://ns.adobe.com/photoshop/1.0/"


def parse_xmp(data: bytes | str | None) -> dict[str, str]:
    """Simple values of the few XMP properties we use, keyed '<ns>|<name>'.

    Safe against hostile input: size is bounded, and a document type declaration (the only way to
    declare entities) makes us skip the packet entirely.
    """
    if data is None:
        return {}
    if isinstance(data, str):
        data = data.encode("utf-8", "ignore")
    if len(data) > MAX_XMP_BYTES:
        return {}
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        return {}
    start = data.find(b"<x:xmpmeta")
    if start < 0:
        start = data.find(b"<rdf:RDF")
    if start < 0:
        return {}
    end = data.rfind(b"</x:xmpmeta>")
    payload = data[start : end + len(b"</x:xmpmeta>")] if end >= 0 else data[start:]
    try:
        root = ET.fromstring(payload)
    except (ET.ParseError, ValueError):
        return {}
    wanted = {
        (NS_EXIF, "DateTimeOriginal"),
        (NS_EXIF, "GPSLatitude"),
        (NS_EXIF, "GPSLongitude"),
        (NS_PS, "DateCreated"),
        (NS_XMP, "CreateDate"),
    }
    out: dict[str, str] = {}

    def consider(tag: str, value: str | None) -> None:
        if value is None or not tag.startswith("{"):
            return
        ns, _, name = tag[1:].partition("}")
        if (ns, name) in wanted and value.strip():
            out.setdefault(f"{ns}|{name}", value.strip())

    for el in root.iter():
        for attr, val in el.attrib.items():
            consider(attr, val)
        if len(el) == 0:
            consider(el.tag, el.text)
    return out


def _xmp_dates(props: dict[str, str]) -> DateClaim | None:
    for key in (f"{NS_EXIF}|DateTimeOriginal", f"{NS_PS}|DateCreated", f"{NS_XMP}|CreateDate"):
        if key in props:
            parsed = parse_xmp_datetime(props[key])
            if parsed:
                dt, prec, off = parsed
                return DateClaim("xmp", dt, prec, off)
    return None


# ---------------------------------------------------------------- reading a file


def _clean_str(v: Any, limit: int = 200) -> str | None:
    if isinstance(v, bytes):
        v = v.decode("utf-8", "ignore")
    if not isinstance(v, str):
        return None
    v = re.sub(r"[\x00-\x1f\x7f]", "", v).strip()
    return v[:limit] or None


def _pos_float(v: Any, hi: float) -> float | None:
    f = _num(v)
    return f if f is not None and 0 < f <= hi else None


def _exif_ifd(exif: Any, tag: int) -> dict:
    try:
        return dict(exif.get_ifd(tag))
    except Exception:
        return {}


def _read_with_pillow(f: BinaryIO, md: Metadata) -> tuple[Any, bytes | None]:
    """Fill md from Pillow. Returns (Exif object or None, xmp bytes or None). Raises if unreadable."""
    from PIL import Image

    saved = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = None  # we only read headers; the previews job decides what to decode
    try:
        return _pillow_headers(f, md)
    finally:
        Image.MAX_IMAGE_PIXELS = saved


def _pillow_headers(f: BinaryIO, md: Metadata) -> tuple[Any, bytes | None]:
    from PIL import Image

    with Image.open(f) as img:
        w, h = img.size
        md.mime_type = _MIME_BY_FORMAT.get(img.format or "")
        xmp: Any = img.info.get("xmp") or img.info.get("XML:com.adobe.xmp")
        exif = None
        try:
            exif = img.getexif()
        except Exception:
            exif = None
        if xmp is None and hasattr(img, "tag_v2"):
            try:
                xmp = img.tag_v2.get(700)
            except Exception:
                xmp = None
        if isinstance(xmp, str):
            xmp = xmp.encode("utf-8", "ignore")
        md.width, md.height = w, h
        return exif, xmp if isinstance(xmp, bytes) else None


def _read_with_vips(f: BinaryIO, md: Metadata) -> tuple[Any, bytes | None]:
    """Fallback for formats Pillow cannot open (HEIC). Reads through our own read-only handle."""
    import pyvips
    from PIL import Image

    f.seek(0)
    src = pyvips.SourceCustom()
    src.on_read(f.read)
    src.on_seek(f.seek)
    img = pyvips.Image.new_from_source(src, "", access="sequential")
    md.width, md.height = img.width, img.height
    md.mime_type = None
    exif = None
    if "exif-data" in img.get_fields():
        blob = bytes(img.get("exif-data"))[:MAX_EXIF_BYTES]
        try:
            exif = Image.Exif()
            exif.load(blob)
        except Exception:
            exif = None
    xmp = bytes(img.get("xmp-data")) if "xmp-data" in img.get_fields() else None
    return exif, xmp


def read_metadata(f: BinaryIO, relative_path: str, *, now: datetime | None = None) -> Metadata:
    """Everything we can learn from one file. Never raises for bad content."""
    now = now or datetime.now()
    md = Metadata()
    exif: Any = None
    xmp: bytes | None = None
    try:
        exif, xmp = _read_with_pillow(f, md)
        md.readable = True
    except Exception:
        try:
            exif, xmp = _read_with_vips(f, md)
            md.readable = True
        except Exception:
            md.readable = False

    folder_year = folder_year_of(relative_path)

    if exif is not None:
        _read_exif(exif, md, now, folder_year)
    try:
        props = parse_xmp(xmp)
    except Exception:
        props = {}
    if props:
        _read_xmp(props, md, now, folder_year)

    # Orientation 5-8 swap the displayed width and height.
    if md.width and md.height and md.orientation in (5, 6, 7, 8):
        md.width, md.height = md.height, md.width

    _add_path_claims(md, relative_path, now)
    return md


def _add_path_claims(md: Metadata, relative_path: str, now: datetime) -> None:
    """Add the file-name and folder date claims, then drop the file's own claims that lie after the
    folder's period. Shared by photos and videos."""
    name = relative_path.rsplit("/", 1)[-1]
    folder = date_from_folders(relative_path, now)
    for source, found in (("file_name", date_from_file_name(name)), ("folder", folder)):
        if found and plausible(found[0], now):
            md.dates.append(DateClaim(source, found[0], found[1]))
    if folder is not None:
        # A date the file gives that lies after its folder's period is a re-save or a bad clock: the
        # folder wins, so the file's claims are not stored at all (stored ones are deleted).
        md.dates = [
            c for c in md.dates if c.source == "folder" or not after_folder_period(c.taken_at, *folder)
        ]


FOLDER_GRACE = timedelta(days=14)  # New Year parties, photos taken after midnight or the day after


def after_folder_period(taken: datetime, folder_start: datetime, precision: str) -> bool:
    """True when `taken` is later than the folder's year, month or day plus FOLDER_GRACE."""
    if precision == "year":
        end = datetime(folder_start.year + 1, 1, 1)
    elif precision == "month":
        end = datetime(folder_start.year + folder_start.month // 12, folder_start.month % 12 + 1, 1)
    else:
        end = folder_start + timedelta(days=1)
    return taken >= end + FOLDER_GRACE


def _read_exif(exif: Any, md: Metadata, now: datetime, folder_year: int | None) -> None:
    def get(ifd: dict | Any, tag: int) -> Any:
        try:
            return ifd.get(tag)
        except Exception:
            return None

    try:
        o = get(exif, 0x0112)
        md.orientation = int(o) if o in (1, 2, 3, 4, 5, 6, 7, 8) else 1
    except Exception:
        md.orientation = 1
    md.camera_make = _clean_str(get(exif, 0x010F))
    md.camera_model = _clean_str(get(exif, 0x0110))
    sub = _exif_ifd(exif, 0x8769)
    md.lens_model = _clean_str(get(sub, 0xA434))
    try:
        iso = get(sub, 0x8827)
        if isinstance(iso, (tuple, list)):
            iso = iso[0] if iso else None
        iso = _num(iso)
        md.iso = int(iso) if iso and 0 < iso < 10_000_000 else None
    except Exception:
        md.iso = None
    md.f_number = _pos_float(get(sub, 0x829D), 1000)
    md.exposure_seconds = _pos_float(get(sub, 0x829A), 100_000)
    md.focal_length_mm = _pos_float(get(sub, 0x920A), 100_000)

    # Creation dates only. 0x0132 (DateTime, IFD0) is the last modification and is never used.
    # 0x9004 (DateTimeDigitized) is the scan time on a scanned print, so it counts only when the
    # file names a camera; when it equals 0x9003 the first tag already gave the same answer.
    has_camera = bool(md.camera_make or md.camera_model)
    candidates = [(0x9003, parse_offset(get(sub, 0x9011)))]
    if has_camera:
        candidates.append((0x9004, parse_offset(get(sub, 0x9010))))
    for tag, off in candidates:
        parsed = parse_exif_datetime(get(sub, tag))
        if parsed is None:
            continue
        dt, prec = parsed
        if not plausible(dt, now) or looks_like_clock_reset(dt, folder_year):
            continue
        md.dates.append(DateClaim("exif", dt, prec, off))
        break

    pos = parse_gps_ifd(_exif_ifd(exif, 0x8825))
    if pos:
        md.locations.append(LocationClaim("exif_gps", pos[0], pos[1]))


def _read_xmp(props: dict[str, str], md: Metadata, now: datetime, folder_year: int | None) -> None:
    claim = _xmp_dates(props)
    if claim and plausible(claim.taken_at, now) and not looks_like_clock_reset(claim.taken_at, folder_year):
        md.dates.append(claim)
    la, lo = props.get(f"{NS_EXIF}|GPSLatitude"), props.get(f"{NS_EXIF}|GPSLongitude")
    if la and lo:
        lat, lon = _xmp_gps_coordinate(la), _xmp_gps_coordinate(lo)
        if valid_position(lat, lon):
            md.locations.append(LocationClaim("xmp", lat, lon))  # type: ignore[arg-type]


# ---------------------------------------------------------------- storing


def _truncate(dt: datetime, precision: str) -> datetime:
    if precision == "year":
        return dt.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    if precision == "month":
        return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if precision == "day":
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if precision == "minute":
        return dt.replace(second=0, microsecond=0)
    return dt.replace(microsecond=0)


async def _upsert_date(conn: AsyncConnection, asset_id: int, c: DateClaim) -> None:
    await conn.execute(
        text(
            """INSERT INTO asset_dates (asset_id, source, taken_at, precision, utc_offset_minutes)
               VALUES (:a, :s, :t, :p, :o)
               ON CONFLICT (asset_id, source) WHERE source <> 'human' DO UPDATE
                 SET taken_at = EXCLUDED.taken_at, precision = EXCLUDED.precision,
                     utc_offset_minutes = EXCLUDED.utc_offset_minutes
                 WHERE (asset_dates.taken_at, asset_dates.precision, asset_dates.utc_offset_minutes)
                       IS DISTINCT FROM (EXCLUDED.taken_at, EXCLUDED.precision, EXCLUDED.utc_offset_minutes)"""
        ),
        {
            "a": asset_id,
            "s": c.source,
            "t": _truncate(c.taken_at, c.precision),
            "p": c.precision,
            "o": c.utc_offset_minutes,
        },
    )


def path_date_claims(relative_paths: list[str], now: datetime) -> list[DateClaim]:
    """The 'folder' and 'file_name' claims that need no file contents. For each source the first path
    (library copies first) that gives a plausible date wins; the same rule as `read_metadata` drops a
    file-name date that lies after its folder's period."""
    found: dict[str, DateClaim] = {}
    folder: tuple[datetime, str] | None = None
    for path in relative_paths:
        f = date_from_folders(path, now)
        if f is not None and plausible(f[0], now) and "folder" not in found:
            found["folder"] = DateClaim("folder", f[0], f[1])
            folder = f
        n = date_from_file_name(path.rsplit("/", 1)[-1])
        if n is not None and plausible(n[0], now) and "file_name" not in found:
            found["file_name"] = DateClaim("file_name", n[0], n[1])
    if folder is not None and "file_name" in found and after_folder_period(found["file_name"].taken_at, *folder):
        del found["file_name"]
    return list(found.values())


async def store_path_dates(conn: AsyncConnection, asset_id: int, relative_paths: list[str], now: datetime) -> int:
    """For a file that cannot be read: add or update only the 'folder' and 'file_name' date claims.
    Nothing is deleted (exif and xmp claims, and earlier path claims, stay); people's decisions are
    protected as in `store_metadata`. Returns the number of claims found."""
    claims = path_date_claims(relative_paths, now)
    for c in claims:
        await _upsert_date(conn, asset_id, c)
    return len(claims)


async def store_metadata(conn: AsyncConnection, asset_id: int, md: Metadata) -> None:
    """Write columns and claims. Claims that disappeared are removed; human decisions are never touched."""
    await conn.execute(
        text(
            """UPDATE assets SET width = :w, height = :h, orientation = :o,
                      mime_type = coalesce(:mime, mime_type),
                      camera_make = :mk, camera_model = :md, lens_model = :lm, iso = :iso,
                      f_number = :fn, exposure_seconds = :ex, focal_length_mm = :fl, metadata_at = now()
               WHERE id = :id"""
        ),
        {
            "id": asset_id,
            "w": md.width,
            "h": md.height,
            "o": md.orientation,
            "mime": md.mime_type,
            "mk": md.camera_make,
            "md": md.camera_model,
            "lm": md.lens_model,
            "iso": md.iso,
            "fn": md.f_number,
            "ex": md.exposure_seconds,
            "fl": md.focal_length_mm,
        },
    )
    if not md.readable:
        # Neither Pillow nor libvips can open it. make_previews owns clearing this when it succeeds.
        await conn.execute(
            text(
                """UPDATE assets SET read_error = 'corrupt_image'
                   WHERE id = :id AND previews_at IS NULL AND read_error IS DISTINCT FROM 'corrupt_image'"""
            ),
            {"id": asset_id},
        )
    by_source = {c.source: c for c in md.dates}
    for source in ("exif", "xmp", "file_name", "folder"):
        c = by_source.get(source)
        if c is None:
            await conn.execute(
                text("DELETE FROM asset_dates WHERE asset_id = :a AND source = :s AND status = 'auto'"),
                {"a": asset_id, "s": source},
            )
            continue
        await _upsert_date(conn, asset_id, c)
    loc_by_source = {c.source: c for c in md.locations}
    for source in ("exif_gps", "xmp"):
        loc = loc_by_source.get(source)
        if loc is None:
            await conn.execute(
                text("DELETE FROM asset_locations WHERE asset_id = :a AND source = :s AND status = 'auto'"),
                {"a": asset_id, "s": source},
            )
            continue
        await conn.execute(
            text(
                """INSERT INTO asset_locations (asset_id, source, lat, lon, status)
                   VALUES (:a, :s, :la, :lo, 'auto')
                   ON CONFLICT (asset_id, source) WHERE source IN ('exif_gps', 'xmp') DO UPDATE
                     SET lat = EXCLUDED.lat, lon = EXCLUDED.lon
                     WHERE asset_locations.status = 'auto'
                       AND (asset_locations.lat, asset_locations.lon) IS DISTINCT FROM (EXCLUDED.lat, EXCLUDED.lon)"""
            ),
            {"a": asset_id, "s": source, "la": loc.lat, "lo": loc.lon},
        )


async def store_video_metadata(conn: AsyncConnection, asset_id: int, md: Metadata) -> None:
    """The video form of `store_metadata`: columns from ffprobe, then the claims. The MIME type is not
    touched (it follows the extension and `assets_mime_kind_check` ties it to the type). Claims of a
    source that disappeared are removed, a person's decisions never; `exif` claims do not exist for
    a video and are left alone."""
    await conn.execute(
        text(
            """UPDATE assets SET width = :w, height = :h, orientation = :o,
                      camera_make = :mk, camera_model = :md,
                      duration_ms = :dur, video_codec = :vc, audio_codec = :ac, metadata_at = now()
               WHERE id = :id AND asset_type = 'video'"""
        ),
        {
            "id": asset_id,
            "w": md.width,
            "h": md.height,
            "o": md.orientation,
            "mk": md.camera_make,
            "md": md.camera_model,
            "dur": md.duration_ms,
            "vc": md.video_codec,
            "ac": md.audio_codec,
        },
    )
    by_source = {c.source: c for c in md.dates}
    for source in ("video_tags", "xmp", "file_name", "folder"):
        c = by_source.get(source)
        if c is None:
            await conn.execute(
                text("DELETE FROM asset_dates WHERE asset_id = :a AND source = :s AND status = 'auto'"),
                {"a": asset_id, "s": source},
            )
            continue
        await _upsert_date(conn, asset_id, c)
    loc_by_source = {c.source: c for c in md.locations}
    for source in ("video_gps", "xmp"):
        loc = loc_by_source.get(source)
        if loc is None:
            await conn.execute(
                text("DELETE FROM asset_locations WHERE asset_id = :a AND source = :s AND status = 'auto'"),
                {"a": asset_id, "s": source},
            )
            continue
        await conn.execute(
            text(
                """INSERT INTO asset_locations (asset_id, source, lat, lon, status)
                   VALUES (:a, :s, :la, :lo, 'auto')
                   ON CONFLICT (asset_id, source) WHERE source IN ('exif_gps', 'video_gps', 'xmp') DO UPDATE
                     SET lat = EXCLUDED.lat, lon = EXCLUDED.lon
                     WHERE asset_locations.status = 'auto'
                       AND (asset_locations.lat, asset_locations.lon) IS DISTINCT FROM (EXCLUDED.lat, EXCLUDED.lon)"""
            ),
            {"a": asset_id, "s": source, "la": loc.lat, "lo": loc.lon},
        )


async def store_unreadable_video(conn: AsyncConnection, asset_id: int, relative_paths: list[str], now: datetime) -> None:
    """ffprobe could not read the video: keep the dates from the names, mark it `corrupt_video` while
    no poster frame exists (`make_previews` clears the mark if it does make one), and note that the
    metadata was tried. Columns and claims from an earlier good read are left as they are."""
    await store_path_dates(conn, asset_id, relative_paths, now)
    await conn.execute(
        text(
            """UPDATE assets SET metadata_at = now(),
                      read_error = CASE WHEN previews_at IS NULL THEN 'corrupt_video' ELSE read_error END
               WHERE id = :id AND asset_type = 'video'"""
        ),
        {"id": asset_id},
    )
