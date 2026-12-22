# ruff: noqa: E501
"""Metadata of a video: size, turn, duration, codecs, camera, date and place, read with ffprobe.

docs/architecture.md "Videos", "Metadata". ffprobe is a separate program called with a time limit, so
a decoder crash never takes the server down. The file is opened read-only through the resolver first
(link and regular-file checks), then ffprobe reads it by path. Nothing here trusts the file: every
value is checked, and implausible dates and positions become "unknown" (no claim).

The parts that need no ffprobe (`video_metadata`, `parse_iso6709`, `claim_time`) are pure so they can
be tested with ffprobe's JSON written by hand.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from .library import open_file, resolve_in
from .metadata import (
    DateClaim,
    LocationClaim,
    Metadata,
    _add_path_claims,
    _clean_str,
    folder_year_of,
    looks_like_clock_reset,
    valid_position,
)

log = logging.getLogger("mm.sync.video")

DEFAULT_FFPROBE = r"D:\MediaManagerData\tools\ffmpeg\bin\ffprobe.exe"
PROBE_TIMEOUT_SECONDS = 60
MIN_VIDEO_YEAR = 1980  # earlier values are the empty values of the formats (1904-01-01, 1970-01-01)
MAX_DURATION_MS = 2_147_483_647  # assets.duration_ms is an integer
MAX_PROBE_BYTES = 16 * 1024 * 1024


class VideoToolMissing(Exception):
    """ffprobe could not be started (not installed, not allowed to run)."""


class VideoProbeTimeout(Exception):
    """ffprobe did not finish in time: an I/O problem, retried, never `corrupt_video`."""


class VideoUnreadable(Exception):
    """ffprobe ran but found no usable video (it failed, printed nonsense, or the file has no video stream)."""


# ---------------------------------------------------------------- running ffprobe


def ffprobe_path(settings: Any) -> str:
    """`Settings.ffprobe` (MM_FFPROBE); without it the default install folder, then PATH."""
    configured = getattr(settings, "ffprobe", None)
    if configured:
        return str(configured)
    if os.path.exists(DEFAULT_FFPROBE):
        return DEFAULT_FFPROBE
    return shutil.which("ffprobe") or DEFAULT_FFPROBE


_zone_warned: set[str] = set()


def video_zone(name: str | None) -> tzinfo | None:
    """The zone for `MM_VIDEO_TIMEZONE`; None means the server's own time zone (`astimezone()`)."""
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # unknown name, or no tz database (Windows needs the tzdata package)
        if name not in _zone_warned:
            _zone_warned.add(name)
            log.warning("time zone %r is not available; the server's own zone is used for videos", name)
        return None


def run_ffprobe(settings: Any, abs_path: str, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> dict:
    """`ffprobe -v error -print_format json -show_format -show_streams`, blocking. The `file:` prefix
    keeps a name from being read as a protocol or an option."""
    cmd = [
        ffprobe_path(settings),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        "file:" + abs_path,
    ]
    extra: dict[str, Any] = {}
    if os.name == "nt":
        extra["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False, **extra
        )
    except subprocess.TimeoutExpired:
        raise VideoProbeTimeout from None
    except OSError:
        raise VideoToolMissing from None
    if done.returncode != 0 or not done.stdout or len(done.stdout) > MAX_PROBE_BYTES:
        raise VideoUnreadable
    try:
        data = json.loads(done.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise VideoUnreadable from None
    if not isinstance(data, dict):
        raise VideoUnreadable
    return data


def read_video(settings: Any, source: Any, root: str, relative_path: str, *, now: datetime | None = None) -> Metadata:
    """Everything ffprobe and the names tell about one video file. Raises OSError (the file cannot be
    opened: try another copy), `VideoToolMissing`, `VideoProbeTimeout` or `VideoUnreadable`."""
    path = resolve_in(settings, source, root, relative_path)
    with open_file(settings, source, root, relative_path):  # read-only open: link and file-type checks
        probe = run_ffprobe(settings, str(path))
    return video_metadata(
        probe,
        relative_path,
        now=now or datetime.now(),
        zone=video_zone(getattr(settings, "video_timezone", "") or ""),
    )


# ---------------------------------------------------------------- reading ffprobe's answer


def _tags(obj: Any) -> dict[str, str]:
    """Tags of a format or stream with lower-case keys and string values."""
    raw = obj.get("tags") if isinstance(obj, dict) else None
    if not isinstance(raw, dict):
        return {}
    return {str(k).lower(): v for k, v in raw.items() if isinstance(v, str)}


def _first_tag(sets: list[dict[str, str]], *names: str) -> str | None:
    for tags in sets:
        for n in names:
            v = tags.get(n)
            if v and v.strip():
                return v.strip()
    return None


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _int_dim(v: Any) -> int | None:
    n = _num(v)
    return int(n) if n is not None and 0 < n <= 100_000 else None


def _ratio(v: Any) -> tuple[int, int] | None:
    """'N:M' (ffprobe's sample_aspect_ratio) or None; '0:1' and 'N/A' mean unknown."""
    if not isinstance(v, str):
        return None
    m = re.fullmatch(r"\s*(\d+)[:/](\d+)\s*", v)
    if not m:
        return None
    n, d = int(m.group(1)), int(m.group(2))
    return (n, d) if n > 0 and d > 0 else None


def rotation_clockwise(stream: dict) -> int:
    """Degrees clockwise (0, 90, 180 or 270) a player turns the picture: the display matrix side data
    (ffprobe reports the counter-clockwise angle), else the older `rotate` tag (clockwise)."""
    angle: float | None = None
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and side.get("rotation") is not None:
            r = _num(side.get("rotation"))
            if r is not None:
                angle = -r
                break
    if angle is None:
        r = _num(_tags(stream).get("rotate"))
        if r is not None:
            angle = r
    if angle is None:
        return 0
    return int(round(angle / 90.0)) % 4 * 90


_ORIENTATION = {0: 1, 90: 6, 180: 3, 270: 8}  # the EXIF value for the same turn

_DATE_RE = re.compile(
    r"^\s*(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:[.,]\d+)?\s*(Z|[+-]\d{2}(?::?\d{2})?)?\s*$"
)


def _parse_stamp(value: str) -> tuple[datetime, int | None, bool] | None:
    """(naive datetime as written, explicit offset in minutes or None, said 'Z') or None."""
    m = _DATE_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s, tz = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(s))
    except ValueError:
        return None
    if tz is None:
        return dt, None, False
    if tz == "Z":
        return dt, None, True
    sign = -1 if tz[0] == "-" else 1
    digits = tz[1:].replace(":", "")
    minutes = sign * (int(digits[:2]) * 60 + (int(digits[2:4]) if len(digits) >= 4 else 0))
    if not -840 <= minutes <= 840:
        return None
    return dt, minutes, False


def claim_time(
    value: str, *, utc_by_format: bool, zone: tzinfo | None, now: datetime
) -> tuple[datetime, int | None] | None:
    """Wall-clock time and offset (minutes) for one creation-time value, or None if implausible.

    `utc_by_format` is true for MP4, MOV, M4V and 3GP, where the value is UTC by the file format: it
    is turned into local time in `zone` (None: the server's own zone) and the zone's offset at that
    moment is returned. Elsewhere the value is local time as written (offset None). A value that
    carries an explicit offset other than zero is local time with that offset in both cases.
    """
    parsed = _parse_stamp(value)
    if parsed is None:
        return None
    dt, offset, _ = parsed
    if dt.year < MIN_VIDEO_YEAR:  # also the empty values 1904-01-01 and 1970-01-01
        return None
    if offset is not None and offset != 0:
        local, off = dt, offset
    elif utc_by_format:
        try:
            aware = dt.replace(tzinfo=UTC).astimezone(zone)
        except (OverflowError, OSError, ValueError):
            return None
        o = aware.utcoffset()
        local = aware.replace(tzinfo=None)
        off = int(o.total_seconds() // 60) if o is not None else None
    else:
        local, off = dt, None
    if local > now + timedelta(days=1):
        return None
    return local, off


_ISO6709 = re.compile(
    r"^\s*([+-])(\d+(?:\.\d+)?)([+-])(\d+(?:\.\d+)?)(?:[+-]\d+(?:\.\d+)?)?(?:CRS\w*)?/?\s*$"
)


def _iso6709_part(sign: str, digits: str, degree_digits: int) -> float | None:
    """One coordinate: DD[.dd], DDMM[.mm] or DDMMSS[.ss] (three degree digits for longitude)."""
    whole = digits.split(".", 1)[0]
    n = len(whole)
    if n == degree_digits:
        value = float(digits)
    elif n == degree_digits + 2:
        deg, minutes = int(whole[:degree_digits]), float(digits[degree_digits:])
        if minutes >= 60:
            return None
        value = deg + minutes / 60
    elif n == degree_digits + 4:
        deg, minutes, seconds = int(whole[:degree_digits]), int(whole[degree_digits : degree_digits + 2]), float(digits[degree_digits + 2 :])
        if minutes >= 60 or seconds >= 60:
            return None
        value = deg + minutes / 60 + seconds / 3600
    else:
        return None
    return -value if sign == "-" else value


def parse_iso6709(value: str) -> tuple[float, float] | None:
    """'+48.8584+002.2945+0035.000/' to (lat, lon). None for anything else, 0,0 and out-of-range values."""
    m = _ISO6709.match(value)
    if not m:
        return None
    lat = _iso6709_part(m.group(1), m.group(2), 2)
    lon = _iso6709_part(m.group(3), m.group(4), 3)
    return (lat, lon) if lat is not None and lon is not None and valid_position(lat, lon) else None  # type: ignore[return-value]


_MAKE = ("com.apple.quicktime.make", "com.android.manufacturer", "make")
_MODEL = ("com.apple.quicktime.model", "com.android.model", "model")
_LOCATION = ("com.apple.quicktime.location.iso6709", "location", "location-eng")
_UTC_FORMATS = {"mov", "mp4", "3gp", "3g2", "m4a", "mj2"}  # ffprobe's format_name "mov,mp4,m4a,3gp,3g2,mj2"


def video_metadata(probe: dict, relative_path: str, *, now: datetime, zone: tzinfo | None = None) -> Metadata:
    """Metadata from ffprobe's JSON and the names. Raises `VideoUnreadable` when there is no video stream."""
    streams = [s for s in probe.get("streams") or [] if isinstance(s, dict)]
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise VideoUnreadable
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fmt = probe.get("format") if isinstance(probe.get("format"), dict) else {}

    md = Metadata(readable=True)

    # Size as displayed: square pixels, then the turn.
    w = _int_dim(video.get("width")) or _int_dim(video.get("coded_width"))
    h = _int_dim(video.get("height")) or _int_dim(video.get("coded_height"))
    sar = _ratio(video.get("sample_aspect_ratio"))
    if w and h and sar and sar[0] != sar[1]:
        w = max(1, round(w * sar[0] / sar[1]))
    turn = rotation_clockwise(video)
    if w and h and turn in (90, 270):
        w, h = h, w
    md.width, md.height = (w, h) if w and h else (None, None)
    md.orientation = _ORIENTATION[turn]

    seconds = _num(fmt.get("duration"))
    if seconds is None or seconds <= 0:
        seconds = _num(video.get("duration"))
    if seconds is not None and seconds > 0:
        ms = round(seconds * 1000)
        md.duration_ms = ms if 0 < ms <= MAX_DURATION_MS else None
    md.video_codec = _clean_str(video.get("codec_name"), 50)
    md.audio_codec = _clean_str(audio.get("codec_name"), 50) if audio else None

    format_tags, video_tags = _tags(fmt), _tags(video)
    all_tags = [format_tags, video_tags] + [_tags(s) for s in streams if s is not video]
    md.camera_make = _clean_str(_first_tag(all_tags, *_MAKE))
    md.camera_model = _clean_str(_first_tag(all_tags, *_MODEL))

    folder_year = folder_year_of(relative_path)
    formats = {x.strip() for x in str(fmt.get("format_name") or "").split(",")}
    utc_by_format = bool(formats & _UTC_FORMATS)

    claim: tuple[datetime, int | None] | None = None
    local_stamp = _first_tag([format_tags, video_tags], "com.apple.quicktime.creationdate")
    if local_stamp:  # local time with its offset: it is not UTC, whatever the container
        claim = claim_time(local_stamp, utc_by_format=False, zone=zone, now=now)
    if claim is None:
        for value in (format_tags.get("creation_time"), video_tags.get("creation_time")):
            if not value:
                continue
            raw = _parse_stamp(value)
            if raw is not None and looks_like_clock_reset(raw[0], folder_year):
                continue  # a camera that lost its clock: 1 January, just after midnight, in the wrong year
            claim = claim_time(value, utc_by_format=utc_by_format, zone=zone, now=now)
            if claim is not None:
                break
    if claim is not None:
        md.dates.append(DateClaim("video_tags", claim[0], "second", claim[1]))

    place = _first_tag(all_tags, *_LOCATION)
    if place:
        pos = parse_iso6709(place)
        if pos:
            md.locations.append(LocationClaim("video_gps", pos[0], pos[1]))

    _add_path_claims(md, relative_path, now)
    return md
