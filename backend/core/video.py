"""The video tools (ffmpeg, ffprobe): found, checked at start, and run with a time limit.

docs/architecture.md, "Videos". They are separate programs, so a crash in a decoder never takes the
server down. Nothing here logs a file name or path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

VERSION_TIMEOUT = 5.0
POSTER_TIMEOUT = 120.0
POSTER_MAX_SIDE = 1600
POSTER_AT_SECONDS = 1.0
POSTER_MIN_DURATION_MS = 2000

# Windows: no console window for each call.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_POSTER_FILTER = (
    "scale=iw*sar:ih,setsar=1,"
    f"scale='min({POSTER_MAX_SIDE},iw)':'min({POSTER_MAX_SIDE},ih)':force_original_aspect_ratio=decrease"
)


class VideoToolMissing(Exception):
    """ffmpeg or ffprobe cannot be started."""


class VideoTimeout(Exception):
    """The tool ran past its time limit and was killed."""


class NoFrame(Exception):
    """ffmpeg ran but gave no picture."""


def tool_path(settings: Any, name: str) -> str | None:
    """The program for `name` ("ffmpeg" or "ffprobe"): the setting if that file exists, else the
    setting looked up on PATH, else the plain name on PATH. None if nothing is found."""
    configured = str(getattr(settings, name, "") or "")
    if configured and os.path.isfile(configured):
        return configured
    for candidate in (configured, name):
        if candidate and (found := shutil.which(candidate)):
            return found
    return None


def _tool_works(path: str) -> bool:
    try:
        done = subprocess.run(  # noqa: S603 - the program is a setting of the admin, no shell
            [path, "-version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=VERSION_TIMEOUT,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def tools_work(settings: Any) -> bool:
    """True if both ffmpeg and ffprobe start and answer `-version` within 5 s each."""
    for name in ("ffmpeg", "ffprobe"):
        path = tool_path(settings, name)
        if path is None or not _tool_works(path):
            return False
    return True


async def check_tools(settings: Any) -> bool:
    return await asyncio.to_thread(tools_work, settings)


def poster_time(duration_ms: int | None) -> float:
    """1.0 s into the video, or the first frame for a clip under 2 s or of unknown length."""
    if duration_ms is not None and duration_ms >= POSTER_MIN_DURATION_MS:
        return POSTER_AT_SECONDS
    return 0.0


def poster_command(ffmpeg: str, file: str | os.PathLike[str], at: float) -> list[str]:
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-ss", f"{at:g}", "-i", os.fspath(file),
        "-map", "0:v:0", "-frames:v", "1", "-an", "-sn",
        "-vf", _POSTER_FILTER,
        "-f", "image2pipe", "-c:v", "png", "-",
    ]  # fmt: skip


def poster_png(settings: Any, file: Path, at: float, timeout: float = POSTER_TIMEOUT) -> bytes:
    """One frame as PNG bytes. Raises VideoToolMissing, VideoTimeout or NoFrame."""
    ffmpeg = tool_path(settings, "ffmpeg")
    if ffmpeg is None:
        raise VideoToolMissing
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            poster_command(ffmpeg, file, at),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except FileNotFoundError as exc:
        raise VideoToolMissing from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoTimeout from exc
    except OSError as exc:  # cannot start (not executable, out of memory)
        raise VideoToolMissing from exc
    if done.returncode != 0 or not done.stdout.startswith(b"\x89PNG"):
        raise NoFrame
    return done.stdout


# ---- Stream links: the token in the path is a password for 6 hours (docs/architecture.md, "Videos").

_STREAM_TOKEN = re.compile(r"/stream/[A-Za-z0-9_-]{20,}")


def redact_stream_tokens(message: str) -> str:
    """`/api/v1/stream/<token>/name` becomes `/api/v1/stream/***/name`."""
    return _STREAM_TOKEN.sub("/stream/***", message)


class RedactStreamTokens(logging.Filter):
    """On every log handler: an access log or an error that shows a stream URL never shows its token."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # a broken format is not our business
            return True
        if "/stream/" in message:
            record.msg, record.args = redact_stream_tokens(message), None
        return True
