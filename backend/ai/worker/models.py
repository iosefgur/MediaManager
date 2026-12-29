"""The two Phase 4 models on the CPU (docs/architecture.md, "AI worker": `fp32-det640-1`, `fp32-1`).

Face recipe: `tools/benchmark/vision.py` with the thresholds written down in the architecture document.
Any change here that could change a result needs a new model version in `config.py`.

Needs numpy, onnxruntime, opencv and tokenizers (backend/ai/worker/requirements.txt). Large model files
are loaded one family at a time in the batch loop: the face pair or the SigLIP image model; the text
model stays loaded for search.

Model files (downloaded by `fetch_models.py`, never in the repository):
  <model dir>/buffalo_l/detection/model.onnx, buffalo_l/recognition/model.onnx
  <model dir>/siglip2/onnx/vision_model.onnx, siglip2/onnx/text_model.onnx, siglip2/tokenizer.json
"""

from __future__ import annotations

import gc
import io
import logging
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, UnidentifiedImageError
from tokenizers import Tokenizer

from backend.ai.worker import clustering, tracks
from backend.ai.worker.config import Config
from backend.ai.worker.errors import ImageUnreadable

log = logging.getLogger("worker.models")

# -- face recipe, version fp32-det640-1
DET_SIZE = 640
DET_MIN_SCORE = 0.6
NMS_IOU = 0.4
MIN_FACE_PIXELS = 24  # shorter side of the box, in pixels of the preview
MAX_FACES = 300
ARCFACE = np.array(
    [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]],
    np.float32,
)
# -- search recipe, version fp32-1
IMAGE_SIZE = 224
TEXT_LENGTH = 64
PROMPT = "this is a photo of {}."
MAX_PIXELS = 100_000_000  # refuse absurd images (previews are 1600 px)


def decode(data: bytes) -> Image.Image:
    """The stored preview as an RGB image. Raises ImageUnreadable."""
    try:
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with Image.open(io.BytesIO(data)) as im:
            return im.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageUnreadable(type(exc).__name__) from exc


def unit(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


def box_iou(a: np.ndarray, b: np.ndarray) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return float(inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter))


def _session(path: Path, threads: int) -> ort.InferenceSession:
    if not path.is_file():
        raise FileNotFoundError(f"model file missing: {path.name}")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])


class FaceEngine:
    def __init__(self, model_dir: Path, threads: int) -> None:
        base = model_dir / "buffalo_l"
        self.detector = _session(base / "detection" / "model.onnx", threads)
        self.recogniser = _session(base / "recognition" / "model.onnx", threads)
        self._det_in = self.detector.get_inputs()[0].name
        self._rec_in = self.recogniser.get_inputs()[0].name

    def detect(self, rgb: np.ndarray) -> list[tuple[float, np.ndarray, np.ndarray]]:
        """(score, box x1 y1 x2 y2, five landmarks) in pixels of `rgb`, best first, after NMS."""
        scale = DET_SIZE / max(rgb.shape[:2])
        small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)[:DET_SIZE, :DET_SIZE]
        canvas = np.zeros((DET_SIZE, DET_SIZE, 3), np.float32)
        canvas[: small.shape[0], : small.shape[1]] = small
        blob = ((canvas - 127.5) / 128).transpose(2, 0, 1)[None]
        out = self.detector.run(None, {self._det_in: blob})
        found = []
        for level, stride in enumerate((8, 16, 32)):
            n = DET_SIZE // stride
            grid = np.stack(np.mgrid[:n, :n][::-1], -1).reshape(-1, 2)
            centres = np.repeat(grid * stride, 2, axis=0).astype(np.float32)
            scores = out[level].ravel()
            keep = scores >= DET_MIN_SCORE
            c, d = centres[keep], out[level + 3][keep] * stride
            boxes = np.hstack([c - d[:, :2], c + d[:, 2:]])
            points = (out[level + 6][keep] * stride).reshape(-1, 5, 2) + c[:, None]
            found += zip(scores[keep], boxes / scale, points / scale, strict=True)
        kept: list[tuple[float, np.ndarray, np.ndarray]] = []
        for face in sorted(found, key=lambda f: -f[0]):
            if all(box_iou(face[1], k[1]) < NMS_IOU for k in kept):
                kept.append(face)
        return kept

    def embed(self, rgb: np.ndarray, points: np.ndarray) -> np.ndarray | None:
        matrix, _ = cv2.estimateAffinePartial2D(points.astype(np.float32), ARCFACE, method=cv2.LMEDS)
        if matrix is None:
            return None
        crop = cv2.warpAffine(rgb, matrix, (112, 112)).astype(np.float32)
        blob = ((crop - 127.5) / 127.5).transpose(2, 0, 1)[None]
        return unit(self.recogniser.run(None, {self._rec_in: blob})[0][0])

    def faces(self, image: Image.Image) -> list[dict]:
        """Result entries of `detect_faces`: box as fractions, score, embedding. Best score first."""
        rgb = np.asarray(image)
        height, width = rgb.shape[:2]
        out: list[dict] = []
        for score, box, points in self.detect(rgb):
            x1, y1 = max(0.0, float(box[0])), max(0.0, float(box[1]))
            x2, y2 = min(float(width), float(box[2])), min(float(height), float(box[3]))
            if min(x2 - x1, y2 - y1) < MIN_FACE_PIXELS:
                continue
            emb = self.embed(rgb, points)
            if emb is None:
                continue
            box = {"x": x1 / width, "y": y1 / height, "w": (x2 - x1) / width, "h": (y2 - y1) / height}
            out.append(
                {
                    "box": box,
                    "detection_score": min(1.0, max(0.0, float(score))),
                    "embedding": np.round(emb, 8).tolist(),
                }
            )
            if len(out) == MAX_FACES:
                break
        return out


    def video_faces(self, image: Image.Image) -> list[dict]:
        """Faces of one video frame for the video method: the photo recipe, plus the video-only filters.

        Each entry: `box`, `detection_score`, `embedding` as for photos, and `px` (shorter side of the
        box in pixels) and `sharp` (variance of the Laplacian of the face, 64 x 64 grey). Faces too
        small or too blurry are left out (`tracks.MIN_FACE_PIXELS`, `tracks.MIN_SHARPNESS`)."""
        rgb = np.asarray(image)
        height, width = rgb.shape[:2]
        out: list[dict] = []
        for score, box, points in self.detect(rgb):
            x1, y1 = max(0.0, float(box[0])), max(0.0, float(box[1]))
            x2, y2 = min(float(width), float(box[2])), min(float(height), float(box[3]))
            px = min(x2 - x1, y2 - y1)
            if px < max(MIN_FACE_PIXELS, tracks.MIN_FACE_PIXELS):
                continue
            grey = cv2.cvtColor(rgb[int(y1) : max(int(y2), int(y1) + 1), int(x1) : max(int(x2), int(x1) + 1)],
                                cv2.COLOR_RGB2GRAY)
            sharp = float(cv2.Laplacian(cv2.resize(grey, (64, 64), interpolation=cv2.INTER_AREA),
                                        cv2.CV_64F).var())
            if sharp < tracks.MIN_SHARPNESS:
                continue
            emb = self.embed(rgb, points)
            if emb is None:
                continue
            out.append(
                {
                    "box": {
                        "x": x1 / width, "y": y1 / height, "w": (x2 - x1) / width, "h": (y2 - y1) / height,
                    },
                    "detection_score": min(1.0, max(0.0, float(score))),
                    "embedding": np.round(emb, 8).tolist(),
                    "px": px,
                    "sharp": sharp,
                }
            )
            if len(out) == MAX_FACES:
                break
        return out


class Siglip2:
    def __init__(self, model_dir: Path, threads: int) -> None:
        self.base = model_dir / "siglip2"
        self.threads = threads
        self.vision: ort.InferenceSession | None = None
        self.text: ort.InferenceSession | None = None
        self.tokenizer: Tokenizer | None = None

    def load_vision(self) -> None:
        if self.vision is None:
            self.vision = _session(self.base / "onnx" / "vision_model.onnx", self.threads)

    def load_text(self, file_name: str = "text_model.onnx") -> None:
        if self.text is None:
            tok = Tokenizer.from_file(str(self.base / "tokenizer.json"))
            # Same IDs as the `transformers` processor with padding="max_length", max_length=64:
            # the end-of-text token is added by the tokenizer, padding is the <pad> token (ID 0).
            tok.enable_truncation(max_length=TEXT_LENGTH)
            tok.enable_padding(length=TEXT_LENGTH, pad_id=0, pad_token="<pad>")
            self.tokenizer = tok
            self.text = _session(self.base / "onnx" / file_name, self.threads)

    def free_vision(self) -> None:
        self.vision = None

    def image_vector(self, image: Image.Image) -> list[float]:
        assert self.vision is not None
        x = np.asarray(image.resize((IMAGE_SIZE, IMAGE_SIZE), Image.BILINEAR), np.float32)
        blob = (x / 127.5 - 1).transpose(2, 0, 1)[None]
        out = self.vision.run(["pooler_output"], {"pixel_values": blob})[0][0]
        return np.round(unit(out), 8).tolist()

    def token_ids(self, text: str) -> np.ndarray:
        assert self.tokenizer is not None
        return np.array([self.tokenizer.encode(PROMPT.format(text)).ids], np.int64)

    def text_vector(self, text: str) -> list[float]:
        assert self.text is not None
        feeds = {"input_ids": self.token_ids(text)}
        names = {i.name for i in self.text.get_inputs()}
        feeds = {k: v for k, v in feeds.items() if k in names}
        out = self.text.run(["pooler_output"], feeds)[0][0]
        return np.round(unit(out), 8).tolist()


class OnnxModels:
    """The `Models` of `runner.py`. The batch loop calls `use_batch`, the search loop `embed_text`."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.siglip = Siglip2(cfg.model_dir, cfg.threads)
        self.face: FaceEngine | None = None

    def load_text(self) -> None:
        self.siglip.load_text()

    def embed_text(self, text: str) -> list[float]:
        return self.siglip.text_vector(text)

    def use_batch(self, kind: str | None) -> None:
        """One large model family at a time (16 GB RAM, other programs running)."""
        if kind == "face":
            self.siglip.free_vision()
            if self.face is None:
                self.face = FaceEngine(self.cfg.model_dir, self.cfg.threads)
        elif kind == "vision":
            self.face = None
            self.siglip.load_vision()
        # kind None (grouping) needs no model: keep what is loaded, the next batch will switch if needed
        gc.collect()

    def detect_faces(self, image: bytes) -> list[dict]:
        assert self.face is not None
        return self.face.faces(decode(image))

    def detect_video_frame(self, image: bytes) -> list[dict]:
        """Candidate faces of one frame (see `FaceEngine.video_faces`)."""
        assert self.face is not None
        return self.face.video_faces(decode(image))

    def build_tracks(self, candidates: list[dict]) -> list[dict]:
        return tracks.build_tracks(candidates)

    def embed_image(self, image: bytes) -> list[float]:
        return self.siglip.image_vector(decode(image))

    def cluster(self, pages: list[bytes], cancelled: Callable[[], bool]) -> list[list[int]]:
        return clustering.cluster_pages(pages, cancelled)
