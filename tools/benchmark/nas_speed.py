"""Measure NAS read speed on photos not read before. Read-only; prints totals only."""
import os
import pathlib
import random
import re
import time

LIBRARY = __import__("os").environ["MM_LIBRARY_ROOT"]  # the photo library, set in the environment
folders = [y.path for y in os.scandir(LIBRARY)
           if y.is_dir() and re.fullmatch(r"\d{4}", y.name) and 1997 <= int(y.name) <= 2026]
files = [os.path.join(d, n) for f in sorted(folders) for d, _, names in os.walk(f)
         for n in sorted(names) if n.lower().endswith((".jpg", ".jpeg"))]
picked = random.Random(99).sample(files, 400)
for label, group in (("random order", picked[:200]), ("folder order", files[len(files) // 2:][:200])):
    start, size = time.perf_counter(), 0
    for path in group:
        size += len(pathlib.Path(path).read_bytes())
    s = time.perf_counter() - start
    print(f"{label}: {size / 1e6:.0f} MB, {size / 1e6 / s:.0f} MB/s, {len(group) / s:.1f} photos/s")
