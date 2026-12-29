"""Settings from environment variables with the prefix MM_. No file inside the repository is read."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MM_", env_file=None, extra="ignore")

    # Fixed by backend/INTERFACES.md.
    database_url: str = Field(repr=False)
    # Since migration 0016 the sources table holds every source folder. library_root only seeds the
    # path of the first source, once (backend/core/sources.py `seed_first_source`).
    library_root: Path | None = None
    library_writable: bool = False
    data_dir: Path  # previews, map file, logs
    output_root: Path | None = None  # the app's own files: <output_root>/<source output_dir>/files
    browse_roots: str = ""  # Linux: starting points of the folder browser, separated by os.pathsep
    first_year: int = 1997
    last_year: int | None = None  # None: no upper limit, 2027 and later are included
    scan_max_missing: int = 1000

    # Server.
    host: str = "0.0.0.0"  # noqa: S104 - inside a container; compose decides what is published
    port: int = 8080
    cors_origins: list[str] = [
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "http://localhost:1420",
    ]
    session_days: int = 90
    max_body_bytes: int = Field(1_048_576, ge=1024)  # larger request bodies get 413
    map_file: str = "map.pmtiles"  # inside data_dir

    # Job runner: small on purpose (4 GB of RAM, no AVX).
    job_concurrency: int = Field(2, ge=1, le=8)
    job_poll_seconds: float = Field(5.0, gt=0)
    job_stop_grace_seconds: float = Field(10.0, ge=0)
    scan_schedule_enabled: bool = False
    scan_interval_days: int = Field(7, ge=1)  # a whole scan of each source every this many days
    watch_enabled: bool = True  # watch the library for changes (a hint; the scan decides)
    watch_polling: bool = False  # true only for network shares; a local disk uses inotify

    # Previews. libvips streams, so its limit can be high; Pillow decodes whole images into memory.
    preview_max_pixels: int = 300_000_000
    preview_max_pixels_fallback: int = 64_000_000
    enqueue_ai_jobs: bool = True  # after previews: detect_faces, embed_image, describe_image

    # Videos (docs/architecture.md, "Videos"): separate programs, called with a time limit.
    ffmpeg: str = r"D:\MediaManagerData\tools\ffmpeg\bin\ffmpeg.exe"  # poster frames
    ffprobe: str = r"D:\MediaManagerData\tools\ffmpeg\bin\ffprobe.exe"  # metadata
    # IANA name for the UTC creation time of MP4/QuickTime files; empty: the server's own zone.
    video_timezone: str = ""
    # Faces in videos (docs/architecture.md, "Faces in videos"). "off": only the admin's trial
    # (`reprocessAssets` detect_video_faces) takes frames; "on": the start-up rule, `requeue` and
    # `make_playback` queue `sample_video_frames` for every visible video whose faces were not looked for.
    video_faces: Literal["off", "on"] = "off"
