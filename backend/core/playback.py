"""Playback copies of videos: the H.264 and AAC MP4 the app plays (docs/architecture.md, "Playback copies").

ffmpeg runs as a separate program with a time limit, so a crash in a decoder never takes the server
down. Nothing here logs a file name or path. The source is only read; the copy is written under
`<data_dir>/playback`, never in a source.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from backend.core.video import _NO_WINDOW, VideoTimeout, VideoToolMissing, tool_path

log = logging.getLogger(__name__)

PROBE_TIMEOUT = 60.0
MIN_LIMIT_SECONDS = 600.0  # at least 10 minutes
LIMIT_FACTOR = 4.0  # four times the duration
UNKNOWN_LIMIT_SECONDS = 7200.0  # 2 hours when the duration is unknown
MIN_FREE_BYTES = 64 * 1024 * 1024  # less free space than this on the data disk: try again later
INTERLACED_ORDERS = ("tt", "bb", "tb", "bt")


class NoVideoStream(Exception):
    """ffprobe ran but found no (readable) video stream."""


def playback_path(data_dir: Path, content_hash: bytes | str) -> Path:
    """`playback/ab/cd/<hash>.mp4`, sharded by the first bytes of the content hash like the previews."""
    digest = content_hash.hex() if isinstance(content_hash, bytes) else content_hash
    return data_dir / "playback" / digest[:2] / digest[2:4] / f"{digest}.mp4"


def temp_path(dest: Path, job_id: int) -> Path:
    """`.<hash>.<job id>.tmp` beside the copy (same folder, so the rename is atomic)."""
    return dest.with_name(f".{dest.stem}.{job_id}.tmp")


def time_limit(duration_seconds: float | None) -> float:
    if duration_seconds is None or duration_seconds <= 0:
        return UNKNOWN_LIMIT_SECONDS
    return max(MIN_LIMIT_SECONDS, LIMIT_FACTOR * duration_seconds)


def probe(settings: Any, file: Path) -> tuple[str, float | None]:
    """(`field_order` of the first video stream, duration in seconds or None).

    Raises VideoToolMissing, VideoTimeout, NoVideoStream (ffprobe failed or found no video)."""
    ffprobe = tool_path(settings, "ffprobe")
    if ffprobe is None:
        raise VideoToolMissing
    cmd = [
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=field_order,duration:format=duration",
        "-of", "json", os.fspath(file),
    ]  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_TIMEOUT,
            creationflags=_NO_WINDOW, check=False,
        )
    except FileNotFoundError as exc:
        raise VideoToolMissing from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoTimeout from exc
    except OSError as exc:
        raise VideoToolMissing from exc
    if done.returncode != 0:
        raise NoVideoStream
    try:
        data = json.loads(done.stdout or b"{}")
    except ValueError:
        raise NoVideoStream from None
    streams = data.get("streams") or []
    if not streams:
        raise NoVideoStream
    order = str(streams[0].get("field_order") or "unknown")
    duration = None
    for raw in ((data.get("format") or {}).get("duration"), streams[0].get("duration")):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            duration = value
            break
    return order, duration


def video_filter(field_order: str) -> str:
    """yadif for every frame of a source known to be interlaced (DV), else only for frames marked so;
    then the displayed size with square pixels, even numbers, 4:2:0."""
    deint = "all" if field_order in INTERLACED_ORDERS else "interlaced"
    return (
        f"yadif=mode=send_frame:deint={deint},"
        "scale=trunc(iw*sar/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p"
    )


def playback_command(
    ffmpeg: str, src: str | os.PathLike[str], tmp: str | os.PathLike[str], field_order: str
) -> list[str]:
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1",
        "-fflags", "+genpts", "-i", os.fspath(src),
        "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
        "-vf", video_filter(field_order),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-profile:v", "high",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2", "-threads", "2",
        "-movflags", "+faststart", "-f", "mp4", os.fspath(tmp),
    ]  # fmt: skip


class FfmpegRun:
    """One running ffmpeg (the command must ask for `-progress pipe:1`). `seconds` is how much of the
    video is done (from `out_time_us`)."""

    def __init__(self, command: list[str], stderr: Any = None) -> None:
        """`stderr`: an open binary file for ffmpeg's messages (default: thrown away)."""
        self.seconds = 0.0
        self._stopped = False
        self.started = time.monotonic()
        try:
            self.proc = subprocess.Popen(  # noqa: S603 - fixed arguments, no shell
                command,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL if stderr is None else stderr,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as exc:
            raise VideoToolMissing from exc
        self._reader = threading.Thread(target=self._read, name="ffmpeg-progress", daemon=True)
        self._reader.start()

    def _read(self) -> None:
        out = self.proc.stdout
        if out is None:
            return
        for raw in out:
            line = raw.decode("ascii", "ignore").strip()
            if line.startswith("out_time_us="):
                try:
                    self.seconds = max(self.seconds, int(line[12:]) / 1_000_000)
                except ValueError:  # "N/A" before the first frame
                    pass

    def running(self) -> bool:
        return self.proc.poll() is None

    @property
    def returncode(self) -> int | None:
        return self.proc.returncode

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self.started

    def kill(self) -> None:
        """Stop ffmpeg (and anything it started) and wait for it; safe to call again."""
        if self._stopped:
            return
        self._stopped = True
        if self.proc.poll() is None:
            if os.name == "nt":  # a wrapper script would leave its child running: kill the whole tree
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(  # noqa: S603, S607 - fixed arguments, no shell
                        ["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                        creationflags=_NO_WINDOW, check=False,
                    )
            with contextlib.suppress(OSError):
                self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.warning("ffmpeg did not stop")
        self._reader.join(timeout=5)
        if self.proc.stdout is not None:
            self.proc.stdout.close()


class Conversion(FfmpegRun):
    """The playback copy: one running ffmpeg."""

    def __init__(self, settings: Any, src: Path, tmp: Path, field_order: str) -> None:
        ffmpeg = tool_path(settings, "ffmpeg")
        if ffmpeg is None:
            raise VideoToolMissing
        super().__init__(playback_command(ffmpeg, src, tmp, field_order))


def flush_file(path: Path) -> None:
    """Make sure the finished copy is on the disk before it is renamed over the old one."""
    with open(path, "rb+") as f:
        os.fsync(f.fileno())
