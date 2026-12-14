"""Count how many photos carry a date, GPS position and camera name. Read-only.

Prints percentages by period only: no filenames, dates, places or coordinates.
"""
import io
import os
import random
import re

from PIL import Image

LIBRARY = __import__("os").environ["MM_LIBRARY_ROOT"]  # the photo library, set in the environment
files = []
for year in os.scandir(LIBRARY):
    if not (year.is_dir() and re.fullmatch(r"\d{4}", year.name) and 1997 <= int(year.name) <= 2026):
        continue
    for folder, subfolders, names in os.walk(year.path):
        subfolders[:] = [s for s in subfolders if s.lower() != "[originals]"]
        files += [(int(year.name), os.path.join(folder, n)) for n in names
                  if n.lower().endswith((".jpg", ".jpeg", ".mpo"))]
rows, unreadable = [], 0
for year, path in random.Random(5).sample(sorted(files), 2000):
    try:
        with open(path, "rb") as f:
            head = f.read(262144)
        exif = Image.open(io.BytesIO(head)).getexif()
        gps, detail = exif.get_ifd(0x8825), exif.get_ifd(0x8769)
        taken = str(detail.get(0x9003) or "")
        valid = bool(re.match(r"(19|20)\d\d:\d\d:\d\d", taken))
        rows.append((year, valid, bool(gps.get(2) and gps.get(4)), bool(exif.get(0x0110)),
                     valid and int(taken[:4]) != year))
    except Exception:
        unreadable += 1
print(f"sampled {len(rows)} of {len(files)}, unreadable {unreadable}")
print("period      photos  date  GPS  camera  date year differs from folder")
for label, a, b in (("1997-2009", 1997, 2009), ("2010-2014", 2010, 2014), ("2015-2019", 2015, 2019),
                    ("2020-2024", 2020, 2024), ("2025-2026", 2025, 2026), ("all", 1997, 2026)):
    g = [r for r in rows if a <= r[0] <= b]
    if g:
        print(f"{label:10} {len(g):6}", *(f"{100 * sum(r[i] for r in g) / len(g):5.1f}%" for i in range(1, 5)))
