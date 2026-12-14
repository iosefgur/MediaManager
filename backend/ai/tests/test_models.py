"""The real models on synthetic images. Skipped unless the packages are installed and `MM_TEST_MODEL_DIR`
points at the model files (same layout as MM_MODEL_DIR). Synthetic pictures only, never photos."""

import io
import os
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")
pytest.importorskip("cv2")
pytest.importorskip("tokenizers")

MODEL_DIR = Path(os.environ.get("MM_TEST_MODEL_DIR", ""))
pytestmark = pytest.mark.skipif(not (MODEL_DIR / "siglip2").is_dir(), reason="no model files")

from PIL import Image, ImageDraw  # noqa: E402

from backend.ai.worker import models as M  # noqa: E402
from backend.ai.worker.errors import ImageUnreadable  # noqa: E402


def synthetic(width=1200, height=800) -> bytes:
    im = Image.new("RGB", (width, height), (90, 140, 200))
    d = ImageDraw.Draw(im)
    d.ellipse((100, 100, 500, 500), fill=(240, 200, 150))
    d.rectangle((600, 300, 1100, 700), fill=(30, 120, 40))
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=80)
    return buf.getvalue()


def test_decode_errors():
    with pytest.raises(ImageUnreadable):
        M.decode(b"not an image")
    assert M.decode(synthetic()).size == (1200, 800)


def test_tokens_follow_the_recipe():
    s = M.Siglip2(MODEL_DIR, 1)
    from tokenizers import Tokenizer

    s.tokenizer = Tokenizer.from_file(str(MODEL_DIR / "siglip2" / "tokenizer.json"))
    s.tokenizer.enable_truncation(max_length=M.TEXT_LENGTH)
    s.tokenizer.enable_padding(length=M.TEXT_LENGTH, pad_id=0, pad_token="<pad>")
    ids = s.token_ids("a beach")[0]
    assert ids.shape == (64,) and ids.dtype == np.int64
    n = int((ids != 0).sum())
    assert ids[n - 1] == 1 and (ids[n:] == 0).all()  # <eos> then <pad>
    long = s.token_ids("word " * 200)[0]
    assert long.shape == (64,) and long[-1] == 1  # truncated, still ends with <eos>


def test_image_and_text_vectors():
    s = M.Siglip2(MODEL_DIR, 2)
    s.load_vision()
    v = np.array(s.image_vector(M.decode(synthetic())))
    assert v.shape == (768,) and abs(np.linalg.norm(v) - 1) < 1e-4
    text_file = "text_model.onnx" if (MODEL_DIR / "siglip2/onnx/text_model.onnx").exists() else "text_model_int8.onnx"
    s.load_text(text_file)
    a, b = np.array(s.text_vector("a beach")), np.array(s.text_vector("a beach"))
    c = np.array(s.text_vector("a birthday party"))
    assert a.shape == (768,) and np.allclose(a, b) and abs(np.linalg.norm(a) - 1) < 1e-4
    assert not np.allclose(a, c)


def test_face_pipeline_runs_on_an_image_without_faces():
    if not (MODEL_DIR / "buffalo_l" / "detection" / "model.onnx").exists():
        pytest.skip("no face model")
    engine = M.FaceEngine(MODEL_DIR, 2)
    faces = engine.faces(M.decode(synthetic()))
    for f in faces:
        b = f["box"]
        assert b["x"] >= 0 and b["x"] + b["w"] <= 1.0000001 and len(f["embedding"]) == 512
