"""Worker settings from environment variables. The token is never logged or put in an exception."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# The two Phase 4 models and the recipes they stand for: docs/architecture.md, "AI worker".
# Change a recipe only together with its version (and the model change that is not designed yet).
FACE_MODEL = {"provider": "local", "name": "buffalo_l", "version": "fp32-det640-1"}
EMBEDDING_MODEL = {"provider": "local", "name": "siglip2-base-patch16-224", "version": "fp32-1"}
# The worker's video method (filters, tracks, the clearest faces; `tracks.py`), reported as `result.method`.
VIDEO_METHOD = "tracks-1"
MODEL_OF_KIND = {"face": FACE_MODEL, "embedding": EMBEDDING_MODEL}
KIND_OF_JOB = {
    "detect_faces": "face",
    "detect_video_faces": "face",
    "cluster_faces": "face",
    "embed_image": "embedding",
    "embed_text": "embedding",
}

DEFAULT_SERVER_URL = "http://127.0.0.1:8775"
DEFAULT_MODEL_DIR = r"D:\MediaManagerData\private\data\models"
_REPO_ROOT = Path(__file__).resolve().parents[3]


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    server_url: str = DEFAULT_SERVER_URL
    token: str = field(default="", repr=False)
    model_dir: Path = Path(DEFAULT_MODEL_DIR)
    threads: int = 2  # onnxruntime intra-op threads; the PC must stay usable
    log_level: str = "INFO"

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> Config:
        e = os.environ if env is None else env
        token = e.get("MM_WORKER_TOKEN", "").strip()
        if not token:
            raise ConfigError("MM_WORKER_TOKEN is not set (create a worker token in the app, admin screen)")
        model_dir = Path(e.get("MM_MODEL_DIR") or DEFAULT_MODEL_DIR).resolve()
        if model_dir == _REPO_ROOT or _REPO_ROOT in model_dir.parents:
            raise ConfigError("MM_MODEL_DIR must be outside the repository")
        try:
            threads = int(e.get("MM_WORKER_THREADS") or 2)
        except ValueError as exc:
            raise ConfigError("MM_WORKER_THREADS must be a number") from exc
        if not 1 <= threads <= 32:
            raise ConfigError("MM_WORKER_THREADS must be between 1 and 32")
        url = (e.get("MM_SERVER_URL") or DEFAULT_SERVER_URL).rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ConfigError("MM_SERVER_URL must start with http:// or https://")
        return Config(url, token, model_dir, threads, (e.get("MM_WORKER_LOG") or "INFO").upper())
