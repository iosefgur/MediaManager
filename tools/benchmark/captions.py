"""Time local caption models through a private Ollama server on this PC.

Captions and server logs stay in the private folder. Only timings and counts are printed.
"""
import base64
import io
import json
import os
import pathlib
import random
import subprocess
import time
import urllib.request

import numpy as np
from PIL import Image

DATA = pathlib.Path(r"D:\MediaManagerData")
PRIVATE = DATA / "private"
HOST = "127.0.0.1:11435"
NAMES = ["qwen3.5:0.8b", "moondream:latest", "qwen3-vl:2b"]
COUNT = 24
PROMPT = ("Describe this family photo. Reply in JSON with: caption (one sentence), scene (a few words), "
          "objects (up to 6 visible things). Mention only what you can see.")
FORMAT = {"type": "object", "required": ["caption", "scene", "objects"], "properties": {
    "caption": {"type": "string"}, "scene": {"type": "string"},
    "objects": {"type": "array", "items": {"type": "string"}, "maxItems": 6}}}


def call(path, body=None, timeout=300):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(f"http://{HOST}{path}", data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as r:
        return json.load(r)


def encode(photo_id):
    image = Image.open(PRIVATE / "previews" / f"{photo_id}.webp").convert("RGB")
    image.thumbnail((768, 768))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88)
    return base64.b64encode(buffer.getvalue()).decode()


def main():
    env = dict(os.environ, OLLAMA_HOST=HOST, OLLAMA_MODELS=str(DATA / "models/ollama"),
               OLLAMA_NO_CLOUD="1",
               # The bundled CUDA build needs a newer driver than 560.94; Vulkan works.
               OLLAMA_VULKAN="1", OLLAMA_LLM_LIBRARY="vulkan", OLLAMA_MAX_LOADED_MODELS="1", OLLAMA_NUM_PARALLEL="1")
    log = open(PRIVATE / "ollama.log", "wb")
    server = subprocess.Popen([str(DATA / "tools/ollama/ollama.exe"), "serve"], env=env, stdout=log, stderr=log)
    results, report = {}, {}
    try:
        for _ in range(60):
            try:
                call("/api/version")
                break
            except OSError:
                time.sleep(1)
        ids = [d["id"] for d in json.loads((PRIVATE / "vision_details.json").read_text(encoding="utf-8"))]
        ids = sorted(random.Random(7).sample(ids, COUNT))
        for name in NAMES:
            print("testing", name, flush=True)
            try:
                call("/api/pull", {"model": name, "stream": False}, 3600)
                body = {"model": name, "prompt": PROMPT, "stream": False, "think": False, "format": FORMAT,
                        "keep_alive": "10m", "options": {"num_ctx": 2048, "num_predict": 200, "temperature": 0}}
                call("/api/generate", {**body, "images": [encode(ids[0])]}, 900)  # load and warm up
                loaded = call("/api/ps")["models"][0]
            except Exception as exc:
                report[name] = {"error": type(exc).__name__}
                continue
            times, valid, errors, results[name] = [], 0, 0, {}
            for photo in ids:
                start = time.perf_counter()
                try:
                    reply = call("/api/generate", {**body, "images": [encode(photo)]})["response"]
                except Exception:
                    errors += 1
                    continue
                times.append(time.perf_counter() - start)
                try:
                    parsed = json.loads(reply)
                    valid += bool(str(parsed["caption"]).strip())
                    results[name][photo] = parsed
                except (ValueError, KeyError, TypeError):
                    results[name][photo] = {"caption": reply}
            report[name] = {"photos": len(times), "errors": errors, "valid_json": valid,
                            "median_s": round(float(np.median(times)), 1) if times else None,
                            "p95_s": round(float(np.percentile(times, 95)), 1) if times else None,
                            "loaded_mb": round(loaded["size"] / 1e6),
                            "share_on_gpu": round(loaded.get("size_vram", 0) / loaded["size"], 2)}
            print(json.dumps(report[name]), flush=True)
            call("/api/generate", {"model": name, "keep_alive": 0})
    finally:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(server.pid)], capture_output=True)
        (PRIVATE / "captions.json").write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
        (DATA / "reports/captions.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


main()
