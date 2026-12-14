"""Copy a small working library from the NAS to D:, keeping the folder structure.

Whole folders are chosen from every year, images only, with their [Originals] copies.
The NAS is only read. Nothing on D: is overwritten. Prints totals only, never names.
"""
import os
import pathlib
import random
import re
import sys

from blake3 import blake3

LIBRARY = __import__("os").environ["MM_LIBRARY_ROOT"]  # the photo library, set in the environment
TARGET = pathlib.Path(r"D:\MediaManagerData\private\library")
EXTENSIONS = {".jpg", ".jpeg", ".mpo", ".png", ".jfif", ".bmp", ".gif", ".psd", ".tif", ".tiff", ".heic", ".webp"}
PER_YEAR, MAX_FOLDER = 130, 200
STANDARD = re.compile(r"\d{4}\\\d\d\\\d\d$")


def is_originals(name):
    return name.lower() == "[originals]"


def find_folders():
    """Return {year: {folder: [image paths]}}; [Originals] files belong to their parent folder."""
    years = {}
    for year in os.scandir(LIBRARY):
        if not (year.is_dir() and re.fullmatch(r"\d{4}", year.name) and 1997 <= int(year.name) <= 2026):
            continue
        folders = years.setdefault(year.name, {})
        for folder, _, names in os.walk(year.path):
            images = [os.path.join(folder, n) for n in names if os.path.splitext(n)[1].lower() in EXTENSIONS]
            owner = os.path.dirname(folder) if is_originals(os.path.basename(folder)) else folder
            if images:
                folders.setdefault(os.path.relpath(owner, LIBRARY), []).extend(images)
    return years


def choose(folders, rng):
    usable = [f for f in sorted(folders) if len(folders[f]) <= MAX_FOLDER]
    rng.shuffle(usable)
    # Put one folder with [Originals] copies and one with a non-standard path first.
    paired = [f for f in usable if any(is_originals(os.path.basename(os.path.dirname(p))) for p in folders[f])]
    odd = [f for f in usable if not STANDARD.match(f)]
    chosen, count = [], 0
    for f in dict.fromkeys(paired[:1] + odd[:1] + usable):
        if count >= PER_YEAR:
            break
        chosen.append(f)
        count += len(folders[f])
    return chosen


def main():
    if TARGET.exists():
        sys.exit("The working library already exists; nothing was copied.")
    years = find_folders()
    rng = random.Random(2026)
    picked = [(f, p) for y in sorted(years) for f in choose(years[y], rng) for p in sorted(years[y][f])]
    copied = failed = originals = size = 0
    hashes, odd = {}, set()
    for folder, source in picked:
        target = TARGET / os.path.relpath(source, LIBRARY)
        try:
            info = os.stat(source)
            with open(source, "rb") as f:
                data = f.read()
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as f:
                f.write(data)
            os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns))
            digest = blake3(data).digest()
            if blake3(target.read_bytes()).digest() != digest:
                raise OSError("copy mismatch")
        except OSError:
            failed += 1
            continue
        copied += 1
        size += len(data)
        originals += is_originals(target.parent.name)
        hashes[digest] = hashes.get(digest, 0) + 1
        if not STANDARD.match(folder):
            odd.add(folder)
    print(f"years {len(years)}, folders {len({f for f, _ in picked})} ({len(odd)} non-standard)")
    print(f"copied and hash-verified {copied}, failed {failed}, {size / 1e9:.1f} GB")
    print(f"[Originals] copies {originals}, exact duplicate copies {sum(n - 1 for n in hashes.values())}")


main()
