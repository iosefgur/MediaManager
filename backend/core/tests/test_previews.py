import io
import struct

import pytest
from PIL import Image, ImageCms

from backend.core.previews import PreviewError, preview_path, render_previews

HASH = bytes(range(32))
BIG = 10**9


def encode(fmt: str, size=(640, 480), mode="RGB", **kw) -> bytes:
    out = io.BytesIO()
    image = Image.new(mode, size, "red" if mode in ("RGB", "RGBA") else 0)
    image.putpixel((0, 0), (0, 0, 255) if mode == "RGB" else image.getpixel((0, 0)))
    image.save(out, fmt, **kw)
    return out.getvalue()


def psd(width=64, height=32) -> bytes:
    header = b"8BPS" + struct.pack(">H6xHIIHH", 1, 3, height, width, 8, 3)
    planes = bytes([255]) * (width * height) + bytes(2 * width * height)  # red
    return header + struct.pack(">III", 0, 0, 0) + struct.pack(">H", 0) + planes


def orient6() -> bytes:
    image = Image.new("RGB", (400, 200), "green")
    exif = Image.Exif()
    exif[0x0112] = 6
    out = io.BytesIO()
    image.save(out, "JPEG", exif=exif)
    return out.getvalue()


def render(tmp_path, data: bytes, max_pixels=BIG, fallback=BIG):
    return render_previews(io.BytesIO(data), tmp_path, HASH, max_pixels, fallback)


CASES = {
    "jpg": lambda: encode("JPEG"),
    "jfif": lambda: encode("JPEG", dpi=(72, 72)),
    "mpo": lambda: encode("JPEG"),  # an MPO starts with a normal JPEG image
    "png": lambda: encode("PNG"),
    "png-alpha": lambda: encode("PNG", mode="RGBA"),
    "png-palette": lambda: encode("PNG", mode="P"),
    "gif": lambda: encode("GIF", mode="P"),
    "bmp": lambda: encode("BMP"),
    "psd": psd,
    "tif": lambda: encode("TIFF"),
    "tif-gray16": lambda: encode("TIFF", mode="I;16"),
    "webp": lambda: encode("WEBP"),
    "gray-jpg": lambda: encode("JPEG", mode="L"),
    "cmyk-jpg": lambda: encode("JPEG", mode="CMYK"),
}


@pytest.mark.parametrize("name", CASES)
def test_every_format(tmp_path, name):
    render(tmp_path, CASES[name]())
    for variant, longest in (("preview", 1600), ("thumb", 320)):
        with Image.open(preview_path(tmp_path, HASH, variant)) as image:
            assert image.format == "WEBP"
            assert max(image.size) <= longest
            assert image.mode in ("RGB", "RGBA")
            assert "icc_profile" not in image.info and "exif" not in image.info
    assert not list(tmp_path.rglob("*.tmp"))


def test_big_image_is_shrunk_small_one_is_not_enlarged(tmp_path):
    assert render(tmp_path, encode("JPEG", (4000, 3000))) == (4000, 3000)
    with Image.open(preview_path(tmp_path, HASH, "preview")) as image:
        assert image.size == (1600, 1200)
    with Image.open(preview_path(tmp_path, HASH, "thumb")) as image:
        assert image.size == (320, 240)
    render(tmp_path, encode("PNG", (100, 50)))
    with Image.open(preview_path(tmp_path, HASH, "preview")) as image:
        assert image.size == (100, 50)


@pytest.mark.parametrize("fallback", [False, True])
def test_orientation_is_applied(tmp_path, fallback):
    data = orient6()
    if fallback:  # the same picture through Pillow, as BMP would go
        from backend.core import previews

        previews._render_pillow(io.BytesIO(data), tmp_path, HASH.hex(), BIG)
        size = (200, 400)
    else:
        size = render(tmp_path, data)
        assert size == (200, 400)
    with Image.open(preview_path(tmp_path, HASH, "preview")) as image:
        assert image.size == (200, 400)


def test_first_frame_of_gif(tmp_path):
    frames = [Image.new("P", (50, 40), 1), Image.new("P", (50, 40), 2)]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:])
    render(tmp_path, out.getvalue())
    with Image.open(preview_path(tmp_path, HASH, "preview")) as image:
        assert image.size == (50, 40)


def test_icc_profile_becomes_srgb_without_profile(tmp_path):
    image = Image.new("RGB", (64, 64), (200, 30, 30))
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    out = io.BytesIO()
    image.save(out, "PNG", icc_profile=profile)
    render(tmp_path, out.getvalue())
    with Image.open(preview_path(tmp_path, HASH, "preview")) as result:
        assert "icc_profile" not in result.info
        assert abs(result.convert("RGB").getpixel((5, 5))[0] - 200) < 8


@pytest.mark.parametrize("data", [b"", b"not an image at all", encode("JPEG")[:40]])
def test_corrupt_files_fail_cleanly(tmp_path, data):
    with pytest.raises(PreviewError) as err:
        render(tmp_path, data)
    assert err.value.code == "corrupt_image" and not err.value.retry
    assert not list(tmp_path.rglob("*.webp"))


def test_pixel_limits(tmp_path):
    big = encode("PNG", (2000, 1000))
    with pytest.raises(PreviewError) as err:
        render(tmp_path, big, max_pixels=1_000_000)
    assert err.value.code == "image_too_large"
    with pytest.raises(PreviewError) as err:  # Pillow path has its own, lower limit
        render(tmp_path, encode("BMP", (2000, 1000)), fallback=1_000_000)
    assert err.value.code == "image_too_large"
    render(tmp_path, big, max_pixels=2_000_000)  # a legitimate large picture passes


def test_read_error_is_retryable(tmp_path):
    class Broken(io.BytesIO):
        def read(self, size=-1):
            raise OSError(5, "I/O error")

    with pytest.raises(PreviewError) as err:
        render_previews(Broken(), tmp_path, HASH, BIG, BIG)
    assert err.value.retry


def test_truncated_photo_still_gets_a_preview(tmp_path):
    data = encode("JPEG", (800, 600), quality=95)
    render(tmp_path, data[: len(data) * 2 // 3])  # most of the picture is better than none
    assert preview_path(tmp_path, HASH, "preview").exists()


def test_making_a_preview_logs_nothing_from_pyvips_at_info(tmp_path, caplog):
    import logging

    logging.getLogger("pyvips").setLevel(logging.NOTSET)  # as after a fresh start, before configuring
    with caplog.at_level(logging.INFO):
        render(tmp_path, encode("JPEG", (900, 700)))
    assert [r for r in caplog.records if r.name.startswith("pyvips") and r.levelno < logging.WARNING] == []
