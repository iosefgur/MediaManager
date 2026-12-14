"""Copy a random sample of Stage 1 photos from the NAS to D:. The NAS is only ever read.

Copies get numbered names; the mapping to real paths stays in the private folder.
Prints totals only, never filenames.
"""
import csv
import os
import pathlib
import random
import re
import sys
import time

from blake3 import blake3

LIBRARY = __import__("os").environ["MM_LIBRARY_ROOT"]  # the photo library, set in the environment
PRIVATE = pathlib.Path(r"D:\MediaManagerData\private")
EXTENSIONS = {".jpg", ".jpeg", ".mpo", ".png", ".jfif", ".bmp"}
COUNT = 200


def find_images():
    by_year = {}
    for year in os.scandir(LIBRARY):
        if not (year.is_dir() and re.fullmatch(r"\d{4}", year.name) and 1997 <= int(year.name) <= 2026):
            continue
        for folder, subfolders, files in os.walk(year.path):
            subfolders[:] = [s for s in subfolders if s.lower() != "[originals]"]
            for name in files:
                if os.path.splitext(name)[1].lower() in EXTENSIONS:
                    by_year.setdefault(year.name, []).append(os.path.join(folder, name))
    return by_year


def choose(by_year, rng):
    """Take photos from each year in turn, so small years are represented."""
    pools = {y: rng.sample(sorted(p), len(p)) for y, p in sorted(by_year.items())}
    chosen = []
    while len(chosen) < COUNT and any(pools.values()):
        for pool in pools.values():
            if pool and len(chosen) < COUNT:
                chosen.append(pool.pop())
    return chosen


def main():
    out = PRIVATE / "sample"
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        sys.exit("The sample folder is not empty; nothing was copied.")
    by_year = find_images()
    rows, total, seconds, failed, changed = [], 0, 0.0, 0, 0
    for i, source in enumerate(choose(by_year, random.Random(2026)), 1):
        target = out / f"{i:04d}{os.path.splitext(source)[1].lower()}"
        try:
            before = os.stat(source)
            start = time.perf_counter()
            with open(source, "rb") as f:
                data = f.read()
            seconds += time.perf_counter() - start
            target.write_bytes(data)
            digest = blake3(data).hexdigest()
            if blake3(target.read_bytes()).hexdigest() != digest:
                raise OSError("copy mismatch")
            after = os.stat(source)
            changed += (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
        except OSError:
            failed += 1
            target.unlink(missing_ok=True)
            continue
        total += len(data)
        rows.append([target.name, source, digest])
    with open(PRIVATE / "manifest.csv", "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([["sample", "source", "blake3"], *rows])
    print(f"library images: {sum(map(len, by_year.values()))} in {len(by_year)} years")
    print(f"copied and hash-verified: {len(rows)}, failed: {failed}, sources changed: {changed}")
    print(f"{total / 1e6:.0f} MB, NAS read speed {total / 1e6 / seconds:.0f} MB/s")


main()
