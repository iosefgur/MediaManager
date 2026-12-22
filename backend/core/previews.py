"""Preview images: 1600 px and 320 px WebP, upright and in sRGB, written atomically.

pyvips does the work (it streams, so memory stays small). Formats libvips cannot read here (BMP,
PSD and others) go through Pillow, which decodes the whole image into memory and therefore has a
lower pixel limit. Metadata is stripped, so GPS data never reaches a preview.
"""

from __future__ import annotations

import io
import logging
import os
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import pyvips
from PIL import Image, ImageCms, ImageFile, ImageOps

SIZES = {"preview": 1600, "thumb": 320}
_QUALITY = {"preview": 80, "thumb": 74}
_ROTATED = {5, 6, 7, 8}  # EXIF orientations that swap width and height

_configured = False
# `keep` replaced the deprecated `strip` in libvips 8.15; the Debian image has an older libvips.
_NO_METADATA = (
    {"keep": "none"} if (pyvips.version(0), pyvips.version(1)) >= (8, 15) else {"strip": True}
)


class PreviewError(Exception):
    """`code` is a job error code; `retry` says whether trying again can help."""

    def __init__(self, code: str, retry: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.retry = retry


class _Unsupported(Exception):
    """libvips has no loader for this file; try Pillow."""


def configure_vips() -> None:
    """Small caches and two threads: the NAS has 4 GB of RAM. libvips detail stays out of the logs."""
    for name in ("pyvips", "pyvips.voperation"):
        logging.getLogger(name).setLevel(logging.WARNING)
    global _configured
    if _configured:
        return
    pyvips.cache_set_max(20)
    pyvips.cache_set_max_mem(32 * 1024 * 1024)
    pyvips.cache_set_max_files(8)
    pyvips.concurrency_set(2)
    _configured = True


def preview_path(data_dir: Path, content_hash: bytes | str, variant: str) -> Path:
    """`previews/ab/cd/<hash>.<size>.webp`, sharded by the first bytes of the content hash."""
    digest = content_hash.hex() if isinstance(content_hash, bytes) else content_hash
    return data_dir / "previews" / digest[:2] / digest[2:4] / f"{digest}.{SIZES[variant]}.webp"


def _write_atomic(dest: Path, save: Callable[[str], None]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        save(str(tmp))
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


class _Reader:
    """Gives libvips a file object, and remembers a read error so it can be told from bad data."""

    def __init__(self, f: BinaryIO) -> None:
        self.f = f
        self.io_error = False
        self.source = pyvips.SourceCustom()
        self.source.on_read(self.read)
        self.source.on_seek(self.seek)

    def read(self, size: int) -> bytes:
        try:
            return self.f.read(size)
        except OSError:
            self.io_error = True
            return b""  # looks like the end of data; the caller checks io_error

    def seek(self, offset: int, whence: int) -> int:
        try:
            return self.f.seek(offset, whence)
        except OSError:
            self.io_error = True
            return -1


def _render_vips(f: BinaryIO, data_dir: Path, digest: str, max_pixels: int) -> tuple[int, int]:
    reader = _Reader(f)
    try:
        header = pyvips.Image.new_from_source(reader.source, "", access="sequential")
    except pyvips.Error as exc:
        if reader.io_error:
            raise PreviewError("io_error", retry=True) from exc
        raise _Unsupported from exc
    width, height = header.width, header.height
    if width * height > max_pixels:
        raise PreviewError("image_too_large")
    if header.get_typeof("orientation") and header.get("orientation") in _ROTATED:
        width, height = height, width
    try:
        big = pyvips.Image.thumbnail_source(
            reader.source,
            SIZES["preview"],
            height=SIZES["preview"],
            size="down",
            export_profile="srgb",
        ).copy_memory()
        small = big.thumbnail_image(
            SIZES["thumb"], height=SIZES["thumb"], size="down", no_rotate=True
        )
        for variant, image in (("preview", big), ("thumb", small)):
            quality = _QUALITY[variant]
            _write_atomic(
                preview_path(data_dir, digest, variant),
                lambda p, image=image, q=quality: image.webpsave(p, Q=q, effort=4, **_NO_METADATA),
            )
    except pyvips.Error as exc:
        if reader.io_error:
            raise PreviewError("io_error", retry=True) from exc
        raise PreviewError("corrupt_image") from exc
    return width, height


def render_poster(png: bytes, data_dir: Path, content_hash: bytes) -> None:
    """Both previews of a video from one poster frame (PNG bytes, already upright and at most
    1600 px, made by ffmpeg): stored and named exactly like a photo's."""
    configure_vips()
    digest = content_hash.hex()
    try:
        big = pyvips.Image.thumbnail_buffer(
            png, SIZES["preview"], height=SIZES["preview"], size="down", export_profile="srgb"
        ).copy_memory()
        small = big.thumbnail_image(SIZES["thumb"], height=SIZES["thumb"], size="down", no_rotate=True)
        for variant, image in (("preview", big), ("thumb", small)):
            quality = _QUALITY[variant]
            _write_atomic(
                preview_path(data_dir, digest, variant),
                lambda p, image=image, q=quality: image.webpsave(p, Q=q, effort=4, **_NO_METADATA),
            )
    except pyvips.Error as exc:
        raise PreviewError("corrupt_video") from exc


def _to_srgb(image: Image.Image) -> Image.Image:
    icc = image.info.get("icc_profile")
    if icc and image.mode in ("RGB", "RGBA", "L", "CMYK"):
        try:
            source = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            target = ImageCms.createProfile("sRGB")
            mode = "RGBA" if image.mode == "RGBA" else "RGB"
            return ImageCms.profileToProfile(image, source, target, outputMode=mode)
        except (ImageCms.PyCMSError, OSError, ValueError):
            pass  # a broken profile must not stop the preview
    if image.mode in ("RGB", "RGBA"):
        return image
    if image.mode in ("P", "PA", "LA") or "transparency" in image.info:
        return image.convert("RGBA")
    if image.mode.startswith("I;16") or image.mode in ("I", "F"):
        return image.point(lambda v: v / 256).convert("L").convert("RGB")
    return image.convert("RGB")


def _pillow_error(exc: Exception) -> PreviewError:
    if isinstance(exc, OSError) and getattr(exc, "errno", None):
        return PreviewError("io_error", retry=True)
    return PreviewError("corrupt_image")  # includes "cannot identify image file"


def _render_pillow(f: BinaryIO, data_dir: Path, digest: str, max_pixels: int) -> tuple[int, int]:
    f.seek(0)
    Image.MAX_IMAGE_PIXELS = None  # the limit below is ours
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with Image.open(f) as opened:
            if opened.width * opened.height > max_pixels:
                raise PreviewError("image_too_large")
            if opened.format == "JPEG":  # decode at reduced size
                opened.draft("RGB", (SIZES["preview"] * 2, SIZES["preview"] * 2))
            upright = ImageOps.exif_transpose(opened)
            width, height = upright.size
            big = _to_srgb(upright)
            big.thumbnail((SIZES["preview"], SIZES["preview"]), Image.Resampling.LANCZOS)
            small = big.copy()
            small.thumbnail((SIZES["thumb"], SIZES["thumb"]), Image.Resampling.LANCZOS)
            for variant, image in (("preview", big), ("thumb", small)):
                quality = _QUALITY[variant]
                _write_atomic(
                    preview_path(data_dir, digest, variant),
                    lambda p, image=image, q=quality: image.save(p, "WEBP", quality=q, method=4),
                )
    except (OSError, SyntaxError, ValueError, EOFError) as exc:
        raise _pillow_error(exc) from exc
    return width, height


def render_previews(
    f: BinaryIO, data_dir: Path, content_hash: bytes, max_pixels: int, max_pixels_fallback: int
) -> tuple[int, int]:
    """Write both previews of the open file; return its size as displayed (after orientation)."""
    configure_vips()
    digest = content_hash.hex()
    try:
        return _render_vips(f, data_dir, digest, max_pixels)
    except _Unsupported:
        return _render_pillow(f, data_dir, digest, max_pixels_fallback)


def render_full_jpeg(f: BinaryIO, max_pixels: int, max_pixels_fallback: int) -> bytes:
    """The photo at full size as an upright sRGB JPEG, for the `full` variant."""
    configure_vips()
    reader = _Reader(f)
    try:
        image = pyvips.Image.new_from_source(reader.source, "", access="sequential")
        if image.width * image.height > max_pixels:
            raise PreviewError("image_too_large")
        if image.get_typeof("orientation") and image.get("orientation") > 1:
            # Turning a picture needs random access; libvips swaps to a temp file when it is big.
            image = pyvips.Image.new_from_source(reader.source, "", access="random").autorot()
        if image.get_typeof("icc-profile-data"):
            image = image.icc_transform("srgb", embedded=True)
        if image.hasalpha():
            image = image.flatten(background=[255, 255, 255])
        if image.interpretation not in ("srgb", "b-w"):
            image = image.colourspace("srgb")
        return image.write_to_buffer(".jpg", Q=90, **_NO_METADATA)
    except pyvips.Error as exc:
        if reader.io_error:
            raise PreviewError("io_error", retry=True) from exc
    f.seek(0)  # libvips cannot read it: Pillow
    try:
        with Image.open(f) as opened:
            if opened.width * opened.height > max_pixels_fallback:
                raise PreviewError("image_too_large")
            image = _to_srgb(ImageOps.exif_transpose(opened)).convert("RGB")
            out = io.BytesIO()
            image.save(out, "JPEG", quality=90)
            return out.getvalue()
    except (OSError, SyntaxError, ValueError, EOFError) as exc:
        raise _pillow_error(exc) from exc
