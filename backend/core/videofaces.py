"""Faces in videos, server side (docs/architecture.md, "Faces in videos"): the frames of a video's
playback copy, the crops of its faces, and their clean-up.

Everything here reads only the local playback copy under `<data_dir>/playback` and writes only under
`<data_dir>/video-frames` and `<data_dir>/video-faces`; a source and the video files are never touched.
ffmpeg runs as a separate program with a time limit. Nothing here logs a file name or path.
"""

from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.core.facecrop import crop_webp
from backend.core.video import _NO_WINDOW, VideoTimeout, VideoToolMissing, tool_path

log = logging.getLogger(__name__)

FRAMES_FOLDER = "video-frames"
CROPS_FOLDER = "video-faces"

EVERY_SECONDS = 10.0  # one frame every 10 s, from 1 s on
FIRST_SECONDS = 1.0  # the first second is often black
SCENE_SCORE = 0.4
SCENE_MIN_GAP_SECONDS = 2.0  # a scene change is taken at least this long after the frame before
MIN_FRAMES = 3
MAX_FRAMES = 400
FALLBACK_FRACTIONS = (0.15, 0.50, 0.85)
MAX_SIDE = 1600
NEAR_IDENTICAL_MAD = 3.0  # mean absolute difference (of 255) of 16 by 16 grey thumbnails
MIN_LIMIT_SECONDS = 300.0  # time limit of one sampling: the duration, at least 5 minutes
SEEK_TIMEOUT = 60.0
MAX_LIVE_DETECT_JOBS = 20  # the lane takes no more frames while this many detect_video_faces are live
KEEP_FRAME_FOLDER_DAYS = 7

_SAMPLE_FILTER = (
    f"select='gte(t,{FIRST_SECONDS:g})*(isnan(prev_selected_t)+gte(t-prev_selected_t,{EVERY_SECONDS:g})"
    f"+gt(scene,{SCENE_SCORE:g})*gte(t-prev_selected_t,{SCENE_MIN_GAP_SECONDS:g}))',showinfo,"
    f"scale='min({MAX_SIDE},iw)':'min({MAX_SIDE},ih)':force_original_aspect_ratio=decrease"
)
_SEEK_FILTER = f"scale='min({MAX_SIDE},iw)':'min({MAX_SIDE},ih)':force_original_aspect_ratio=decrease"
_SHOWINFO = re.compile(r"showinfo.*\bpts_time:\s*(-?[0-9.]+)")
_TEMP_FOLDER = re.compile(r"^\.(\d+)\.(\d+)\.tmp(\.log)?$")


# ---------------------------------------------------------------- paths


def frames_root(data_dir: Path) -> Path:
    return data_dir / FRAMES_FOLDER


def frames_dir(data_dir: Path, asset_id: int) -> Path:
    """`video-frames/<asset id>`: the frames of one video until its faces are stored."""
    return frames_root(data_dir) / str(asset_id)


def frame_path(data_dir: Path, asset_id: int, ms: int) -> Path:
    return frames_dir(data_dir, asset_id) / f"{int(ms)}.jpg"


def temp_frames_dir(data_dir: Path, asset_id: int, job_id: int) -> Path:
    """Where one sampling writes, beside the final folder (same disk: the rename is atomic)."""
    return frames_root(data_dir) / f".{asset_id}.{job_id}.tmp"


def crop_path(data_dir: Path, content_hash: bytes | str, face_id: int) -> Path:
    """`video-faces/ab/cd/<hash>/<face id>.webp`, sharded by the content hash like the previews."""
    digest = content_hash if isinstance(content_hash, str) else bytes(content_hash).hex()
    return data_dir / CROPS_FOLDER / digest[:2] / digest[2:4] / digest / f"{face_id}.webp"


# ---------------------------------------------------------------- crops (called by backend.ai.store)


def _write_atomic(dest: Path, body: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(body)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)  # gone after a successful replace


def write_face_crop(
    data_dir: Path,
    content_hash: bytes | str,
    asset_id: int,
    face_id: int,
    frame_ms: int,
    box: tuple[float, float, float, float],
) -> Path:
    """Cut the crop of a video face from its frame (`video-frames/<asset id>/<frame_ms>.jpg`, `box` in
    fractions of the frame) and keep it at `crop_path`. Blocking: call it in a thread. Raises OSError
    if the frame cannot be read or the crop cannot be written; a crop is written to a temporary name
    and renamed, so a half file is never served."""
    body = crop_webp(frame_path(data_dir, asset_id, frame_ms).read_bytes(), box)
    dest = crop_path(data_dir, content_hash, face_id)
    _write_atomic(dest, body)
    return dest


def delete_face_crops(data_dir: Path, content_hash: bytes | str, face_ids: Iterable[int]) -> None:
    """Delete the stored crops of these faces (after the commit that deleted the faces)."""
    folder = None
    for face_id in face_ids:
        path = crop_path(data_dir, content_hash, face_id)
        folder = path.parent
        path.unlink(missing_ok=True)
    if folder is not None:
        try:
            folder.rmdir()  # only if it is empty
        except OSError:
            pass


def delete_frames(data_dir: Path, asset_id: int) -> None:
    """Delete the frames of a video (after its faces are stored, or when the job failed for good)."""
    shutil.rmtree(frames_dir(data_dir, asset_id), ignore_errors=True)


def frames_present(data_dir: Path, asset_id: int, frames: list[dict]) -> bool:
    """Every frame of the job's list is still on the disk."""
    folder = frames_dir(data_dir, asset_id)
    return all((folder / f"{int(f['ms'])}.jpg").is_file() for f in frames)


# ---------------------------------------------------------------- sampling


class CannotSample(Exception):
    """The playback copy gave no frame."""


def sample_command(ffmpeg: str, src: Path, out_dir: Path) -> list[str]:
    """One frame every 10 s from 1 s on, and one at each scene change, as `<n>.jpg` (n from 1, in
    time order). `showinfo` writes each frame's time to ffmpeg's messages (`parse_times`)."""
    return [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "info", "-nostats", "-progress", "pipe:1",
        "-i", os.fspath(src), "-map", "0:v:0", "-an", "-sn", "-dn",
        "-vf", _SAMPLE_FILTER, "-fps_mode", "passthrough", "-q:v", "3",
        "-f", "image2", os.fspath(out_dir / "%d.jpg"),
    ]  # fmt: skip


def parse_times(log_path: Path) -> list[float]:
    """The time in seconds of each frame ffmpeg wrote, in order, from its `showinfo` lines."""
    times = []
    try:
        with open(log_path, "rb") as f:
            for raw in f:
                m = _SHOWINFO.search(raw.decode("utf-8", "ignore"))
                if m:
                    try:
                        times.append(float(m.group(1)))
                    except ValueError:
                        continue
    except OSError:
        return []
    return times


def time_limit(duration_seconds: float | None) -> float:
    return max(MIN_LIMIT_SECONDS, duration_seconds or 0.0)


def _signature(path: Path) -> bytes | None:
    """A 16 by 16 grey thumbnail (256 bytes), or None if the frame cannot be read."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as im:
            im.draft("L", (64, 64))  # JPEG: decode at a fraction of the size
            return im.convert("L").resize((16, 16), Image.Resampling.BOX).tobytes()
    except (OSError, UnidentifiedImageError, ValueError):
        return None


def _mad(a: bytes, b: bytes) -> float:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True)) / len(a)


def _size(path: Path) -> tuple[int, int] | None:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as im:
            return im.size
    except (OSError, UnidentifiedImageError, ValueError):
        return None


@dataclass
class Frame:
    ms: int
    width: int
    height: int
    path: Path

    def entry(self) -> dict:
        return {"ms": self.ms, "width": self.width, "height": self.height}


def spread(items: list, n: int) -> list:
    """`n` items spread evenly over the list (first and last included), in order."""
    if len(items) <= n:
        return list(items)
    if n == 1:
        return [items[0]]
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def keep_frames(out_dir: Path, times: list[float]) -> list[Frame]:
    """Name the sampled frames by time (`<ms>.jpg`), drop the near-identical ones (mean absolute
    difference of 16 by 16 grey thumbnails under 3 from the last one kept) and keep at most 400,
    spread evenly. Frames that cannot be read are dropped. Returns [] if the files and times disagree."""
    files = sorted(
        (p for p in out_dir.glob("*.jpg") if p.stem.isdigit()), key=lambda p: int(p.stem)
    )
    if len(files) != len(times):
        for p in files:
            p.unlink(missing_ok=True)
        return []
    kept: list[Frame] = []
    last_sig: bytes | None = None
    used: set[int] = set()
    for path, seconds in zip(files, times, strict=True):
        ms = max(0, round(seconds * 1000))
        sig = _signature(path)
        size = _size(path)
        ok = sig is not None and size is not None and ms not in used
        if ok and last_sig is not None and _mad(sig, last_sig) < NEAR_IDENTICAL_MAD:
            ok = False
        if not ok:
            path.unlink(missing_ok=True)
            continue
        used.add(ms)
        last_sig = sig
        kept.append(Frame(ms, size[0], size[1], path))
    chosen = spread(kept, MAX_FRAMES)
    keep_paths = {f.path for f in chosen}
    for f in kept:
        if f.path not in keep_paths:
            f.path.unlink(missing_ok=True)
    named = []
    for f in chosen:  # `<n>.jpg` -> `<ms>.jpg` (a name can be both: go through a temporary name)
        tmp = f.path.with_name(f"t{f.ms}.tmp")
        os.replace(f.path, tmp)
        named.append((f, tmp))
    for f, tmp in named:
        f.path = f.path.with_name(f"{f.ms}.jpg")
        os.replace(tmp, f.path)
    return [f for f, _ in named]


def frame_at(settings: Any, src: Path, seconds: float, dest: Path, timeout: float = SEEK_TIMEOUT) -> bool:
    """One frame at `seconds` into the copy, written to `dest` (JPEG, at most 1600 px). False if the
    copy gave no picture. Raises VideoToolMissing, VideoTimeout."""
    ffmpeg = tool_path(settings, "ffmpeg")
    if ffmpeg is None:
        raise VideoToolMissing
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", f"{max(seconds, 0.0):.3f}",
        "-i", os.fspath(src), "-map", "0:v:0", "-an", "-sn", "-frames:v", "1",
        "-vf", _SEEK_FILTER, "-q:v", "3", "-y", "-f", "image2", os.fspath(dest),
    ]  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603 - fixed arguments, no shell
            cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            creationflags=_NO_WINDOW, check=False,
        )
    except FileNotFoundError as exc:
        raise VideoToolMissing from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoTimeout from exc
    except OSError as exc:
        raise VideoToolMissing from exc
    return done.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def fallback_frames(settings: Any, src: Path, out_dir: Path, duration_ms: int) -> list[Frame]:
    """A short or still clip: frames at 15%, 50% and 85% of its duration (replaces any others)."""
    for p in out_dir.glob("*"):
        p.unlink(missing_ok=True)
    frames: list[Frame] = []
    used: set[int] = set()
    for fraction in FALLBACK_FRACTIONS:
        ms = round(duration_ms * fraction)
        if ms in used:
            continue
        dest = out_dir / f"{ms}.jpg"
        if frame_at(settings, src, ms / 1000, dest):
            size = _size(dest)
            if size is not None:
                used.add(ms)
                frames.append(Frame(ms, size[0], size[1], dest))
                continue
        dest.unlink(missing_ok=True)
    return frames


def publish_frames(data_dir: Path, asset_id: int, tmp: Path) -> Path:
    """Move a finished temporary folder over the video's frames folder."""
    dest = frames_dir(data_dir, asset_id)
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(tmp, dest)
    return dest


# ---------------------------------------------------------------- crops cut again from the playback copy


def recut_crop(settings: Any, playback: Path, ms: int, box: tuple[float, float, float, float]) -> bytes:
    """The crop of a video face cut from the playback copy at `ms` (one ffmpeg seek, the same scale as
    the frames). Raises FileNotFoundError (no copy), VideoToolMissing, VideoTimeout, CannotSample."""
    if not playback.is_file():
        raise FileNotFoundError
    scratch = playback.parent / f".{playback.stem}.{os.getpid()}.{threading.get_ident()}.cut.jpg"
    try:
        if not frame_at(settings, playback, ms / 1000, scratch):
            raise CannotSample
        return crop_webp(scratch.read_bytes(), box)
    finally:
        scratch.unlink(missing_ok=True)


def store_crop(path: Path, body: bytes) -> None:
    """Keep a crop made by `recut_crop`; the file is only an optimisation, so a failure is ignored."""
    try:
        _write_atomic(path, body)
    except OSError:
        pass


# ---------------------------------------------------------------- clean-up


def clean_stale_frames(data_dir: Path, live_asset_ids: set[int], now: float | None = None) -> int:
    """Daily: delete frame folders older than 7 days whose video has no live `detect_video_faces` job,
    and temporary folders of a sampling that died more than a day ago. Returns how many were deleted."""
    root = frames_root(data_dir)
    now = time.time() if now is None else now
    removed = 0
    try:
        entries = list(os.scandir(root))
    except OSError:
        return 0
    for entry in entries:
        try:
            age = now - entry.stat().st_mtime
        except OSError:
            continue
        is_dir = entry.is_dir(follow_symlinks=False)
        if _TEMP_FOLDER.match(entry.name):
            stale = age > 86400
        else:
            stale = (
                is_dir and entry.name.isdigit() and age > KEEP_FRAME_FOLDER_DAYS * 86400
                and int(entry.name) not in live_asset_ids
            )
        if stale:
            if is_dir:
                shutil.rmtree(entry.path, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    os.unlink(entry.path)
            removed += 1
    return removed
