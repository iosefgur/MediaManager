"""Checking vectors and boxes that a worker sends, and writing vectors for pgvector. No numpy needed."""

from __future__ import annotations

import math
from collections.abc import Sequence

UNIT_TOLERANCE = 0.01  # docs/openapi.yaml, completeJob: length 1 within 0.01
BOX_SLACK = 0.001  # the faces table allows x + w up to 1.001


class ResultInvalid(ValueError):
    """A worker result breaks the contract: the API answers 422 `validation_failed` and stores nothing."""


def check_embedding(values: object, dims: int, what: str = "embedding") -> list[float]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)) or len(values) != dims:
        raise ResultInvalid(f"{what} must be {dims} numbers")
    out: list[float] = []
    for v in values:
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            raise ResultInvalid(f"{what} must contain only finite numbers")
        out.append(float(v))
    norm = math.sqrt(sum(v * v for v in out))
    if abs(norm - 1.0) > UNIT_TOLERANCE:
        raise ResultInvalid(f"{what} must have length 1")
    return out


def check_box(box: object) -> tuple[float, float, float, float]:
    """Returns (x, y, w, h), with w and h cut so the box ends at the image edge."""
    try:
        x, y, w, h = (float(box[k]) for k in ("x", "y", "w", "h"))  # type: ignore[index]
    except (KeyError, TypeError, ValueError) as exc:
        raise ResultInvalid("box needs x, y, w and h") from exc
    if not all(math.isfinite(v) for v in (x, y, w, h)):
        raise ResultInvalid("box must be finite")
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > 1 + BOX_SLACK or y + h > 1 + BOX_SLACK:
        raise ResultInvalid("box is outside the image")
    return x, y, min(w, 1.0 - x), min(h, 1.0 - y)


def check_score(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
        raise ResultInvalid("detection_score must be between 0 and 1")
    return float(value)


def vector_literal(values: Sequence[float]) -> str:
    """pgvector text form, for `CAST(:v AS vector)`."""
    return "[" + ",".join(f"{v:.9g}" for v in values) + "]"


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Overlap of two (x, y, w, h) boxes. Fractions of one image, so the aspect ratio does not matter."""
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    inter = w * h
    return inter / (a[2] * a[3] + b[2] * b[3] - inter)
