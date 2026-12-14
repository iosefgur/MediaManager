"""Time thumbnails, face models and search embeddings on the local sample.

Per-photo results go to the private folder. Only totals are printed or reported.
"""
import json
import pathlib
import time

import cv2
import numpy as np
import onnxruntime as ort
import psutil
from PIL import Image, ImageOps
from tokenizers import Tokenizer

DATA = pathlib.Path(r"D:\MediaManagerData")
MODELS, PRIVATE = DATA / "models", DATA / "private"
ARCFACE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                    [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)
SCENES = ["a beach", "a birthday party", "a wedding", "a family portrait", "a forest", "mountains",
          "a city street", "a home interior", "a restaurant meal", "a playground", "snow in winter",
          "a swimming pool", "a garden", "a concert or stage show", "a school event", "a car trip",
          "a pet", "a document or screenshot", "a sunset", "a museum"]


def session(path):
    return ort.InferenceSession(str(MODELS / path), providers=["CPUExecutionProvider"])


def iou(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    area = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    return w * h / (area(a) + area(b) - w * h)


class Faces:
    def __init__(self, name):
        self.detector = session(f"{name}/detection/model.onnx")
        self.recogniser = session(f"{name}/recognition/model.onnx")

    def detect(self, rgb, threshold=0.6):
        scale = 640 / max(rgb.shape[:2])
        small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)[:640, :640]
        canvas = np.zeros((640, 640, 3), np.float32)
        canvas[:small.shape[0], :small.shape[1]] = small
        blob = ((canvas - 127.5) / 128).transpose(2, 0, 1)[None]
        out = self.detector.run(None, {"input.1": blob})
        found = []
        for level, stride in enumerate((8, 16, 32)):
            n = 640 // stride
            grid = np.stack(np.mgrid[:n, :n][::-1], -1).reshape(-1, 2)
            centres = np.repeat(grid * stride, 2, axis=0).astype(np.float32)
            scores = out[level].ravel()
            keep = scores >= threshold
            c, d = centres[keep], out[level + 3][keep] * stride
            boxes = np.hstack([c - d[:, :2], c + d[:, 2:]])
            points = (out[level + 6][keep] * stride).reshape(-1, 5, 2) + c[:, None]
            found += zip(scores[keep], boxes / scale, points / scale)
        kept = []
        for face in sorted(found, key=lambda f: -f[0]):
            if all(iou(face[1], k[1]) < 0.4 for k in kept):
                kept.append(face)
        return kept

    def embed(self, rgb, points):
        matrix, _ = cv2.estimateAffinePartial2D(points.astype(np.float32), ARCFACE, method=cv2.LMEDS)
        crop = cv2.warpAffine(rgb, matrix, (112, 112)).astype(np.float32)
        v = self.recogniser.run(None, {"input.1": ((crop - 127.5) / 127.5).transpose(2, 0, 1)[None]})[0][0]
        return v / np.linalg.norm(v)


def timing(values):
    return {"median_s": round(float(np.median(values)), 3), "p95_s": round(float(np.percentile(values, 95)), 3),
            "mean_s": round(float(np.mean(values)), 3)}


def unit(v):
    return v / np.linalg.norm(v, axis=-1, keepdims=True)


def main():
    files = sorted((PRIVATE / "sample").iterdir())
    thumbs = PRIVATE / "previews"
    thumbs.mkdir(exist_ok=True)
    times = {k: [] for k in ("decode_and_thumbnails", "buffalo_s", "buffalo_l", "siglip2_fp32", "siglip2_int8")}
    face_models = {n: Faces(n) for n in ("buffalo_s", "buffalo_l")}
    image_models = {"siglip2_fp32": session("siglip2/onnx/vision_model.onnx"),
                    "siglip2_int8": session("siglip2/onnx/vision_model_int8.onnx")}
    vectors = {n: [] for n in image_models}
    embeddings = {n: [] for n in face_models}
    details, failed, preview_bytes, matched, sizes = [], 0, 0, 0, []
    for path in files:
        try:
            start = time.perf_counter()
            with Image.open(path) as im:
                image = ImageOps.exif_transpose(im).convert("RGB")
            preview = image.copy()
            preview.thumbnail((1600, 1600))
            small = preview.copy()
            small.thumbnail((320, 320))
            preview.save(thumbs / f"{path.stem}.webp", quality=80)
            small.save(thumbs / f"{path.stem}_s.webp", quality=75)
            times["decode_and_thumbnails"].append(time.perf_counter() - start)
        except Exception:
            failed += 1
            continue
        preview_bytes += sum((thumbs / f"{path.stem}{s}.webp").stat().st_size for s in ("", "_s"))
        sizes.append(image.width * image.height / 1e6)
        rgb = np.asarray(preview)
        boxes = {}
        for name, model in face_models.items():
            start = time.perf_counter()
            faces = model.detect(rgb)
            vecs = [model.embed(rgb, f[2]) for f in faces]
            times[name].append(time.perf_counter() - start)
            boxes[name] = [f[1].tolist() for f in faces]
            embeddings[name] += [(len(details), v) for v in vecs]
        matched += sum(any(iou(s, l) > 0.4 for s in boxes["buffalo_s"]) for l in boxes["buffalo_l"])
        for name, model in image_models.items():
            start = time.perf_counter()
            x = np.asarray(preview.resize((224, 224), Image.BILINEAR), np.float32)
            out = model.run(["pooler_output"], {"pixel_values": (x / 127.5 - 1).transpose(2, 0, 1)[None]})[0][0]
            times[name].append(time.perf_counter() - start)
            vectors[name].append(unit(out))
        details.append({"id": path.stem, "width": preview.width, "height": preview.height, "faces": boxes})

    tokenizer = Tokenizer.from_file(str(MODELS / "siglip2/tokenizer.json"))
    text = session("siglip2/onnx/text_model_int8.onnx")
    ids = np.array([tokenizer.encode(f"this is a photo of {s}.").ids[:64] for s in SCENES], np.int64)
    start = time.perf_counter()
    words = unit(text.run(["pooler_output"], {"input_ids": ids})[0])
    query_s = (time.perf_counter() - start) / len(SCENES)
    fp, q8 = (np.array(vectors[n]) for n in image_models)
    tops = {n: (np.array(v) @ words.T).argsort(1)[:, ::-1] for n, v in vectors.items()}
    for i, d in enumerate(details):
        d["scenes"] = [SCENES[j] for j in tops["siglip2_fp32"][i][:3]]

    def neighbours(v):
        s = v @ v.T
        np.fill_diagonal(s, -9)
        return s.argsort(1)[:, -5:]

    overlap = np.mean([len(set(a) & set(b)) / 5 for a, b in zip(neighbours(fp), neighbours(q8))])
    # Two faces in one photo are almost always different people, so high similarity means a false match.
    false_match = {}
    for name, items in embeddings.items():
        same = [float(a @ b) for i, (p, a) in enumerate(items) for q, b in items[i + 1:] if p == q]
        false_match[name] = {"same_photo_pairs": len(same),
                             "pairs_above_0.4": sum(s > 0.4 for s in same), "pairs_above_0.5": sum(s > 0.5 for s in same)}
    report = {
        "photos": len(files), "unreadable": failed, "median_megapixels": round(float(np.median(sizes)), 1),
        "timings": {k: timing(v) for k, v in times.items()},
        "preview_kb_per_photo": round(preview_bytes / len(details) / 1000),
        "faces_found": {n: len(v) for n, v in embeddings.items()},
        "buffalo_l_faces_also_found_by_s": matched,
        "photos_with_faces": sum(bool(d["faces"]["buffalo_l"]) for d in details),
        "false_match_check": false_match,
        "siglip_text_query_s": round(query_s, 3),
        "int8_vs_fp32": {"top5_neighbour_overlap": round(float(overlap), 2),
                         "same_top_scene": round(float((tops["siglip2_fp32"][:, 0] == tops["siglip2_int8"][:, 0]).mean()), 2),
                         "mean_cosine": round(float((fp * q8).sum(1).mean()), 3)},
        "peak_ram_mb": round(psutil.Process().memory_info().peak_wset / 1e6),
    }
    (PRIVATE / "vision_details.json").write_text(json.dumps(details), encoding="utf-8")
    (DATA / "reports/vision.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


main()
