"""Record or check BLAKE3, size and mtime of every file in the working library. Prints totals only."""
import json
import os
import sys

from blake3 import blake3

ROOT = r"D:\MediaManagerData\private\library"
STORE = r"D:\MediaManagerData\private\fingerprint.json"


def snapshot():
    out = {}
    for folder, _, names in os.walk(ROOT):
        for n in names:
            p = os.path.join(folder, n)
            st = os.stat(p)
            with open(p, "rb") as f:
                out[os.path.relpath(p, ROOT)] = [blake3(f.read()).hexdigest(), st.st_size, st.st_mtime_ns]
    return out


now = snapshot()
if sys.argv[1:] == ["record"]:
    with open(STORE, "w", encoding="utf-8") as f:
        json.dump(now, f)
    print(f"recorded {len(now)} files")
else:
    with open(STORE, encoding="utf-8") as f:
        before = json.load(f)
    changed = sum(1 for k in before if k in now and now[k] != before[k])
    print(f"files before {len(before)}, now {len(now)}, missing {len(set(before) - set(now))}, "
          f"new {len(set(now) - set(before))}, changed {changed}")
