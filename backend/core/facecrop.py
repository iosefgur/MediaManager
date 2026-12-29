"""The square WebP crop around a face (up to 256 px). One rule for photos (`getFaceImage`, cut from the
preview) and for videos (cut from a frame when the faces are stored; docs/architecture.md, "Faces in
videos", "Crops")."""

from __future__ import annotations

import io

CROP_SIDE_FACTOR = 1.6  # the crop is the face with some room around it
CROP_PIXELS = 256


def crop_webp(data: bytes, box: tuple[float, float, float, float]) -> bytes:
    """`data` is an image file (WebP, JPEG, ...), `box` (x, y, w, h) in fractions of it."""
    from PIL import Image

    x, y, w, h = box
    with Image.open(io.BytesIO(data)) as image:
        image.load()
        width, height = image.size
        side = min(max(w * width, h * height) * CROP_SIDE_FACTOR, width, height)
        side = max(side, 1.0)
        left = min(max((x + w / 2) * width - side / 2, 0), width - side)
        top = min(max((y + h / 2) * height - side / 2, 0), height - side)
        piece = image.convert("RGB").crop(
            (round(left), round(top), round(left + side), round(top + side))
        )
        if piece.width > CROP_PIXELS:
            piece = piece.resize((CROP_PIXELS, CROP_PIXELS), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        piece.save(out, "WEBP", quality=80)
        return out.getvalue()
