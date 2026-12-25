"""Search review: photos of past searches in score order, so the user can mark where results stop
being right (context.md, "Search review"; approved 2026-12-24).

  python tools/review/search_review.py build   # reads scores from the database (read-only), writes .work/search-review/data.json
  python tools/review/search_review.py serve   # asks for your sign-in, opens the page; marks go to .work/search-review/marks.json

Nothing in the database or the library is changed. Images come from the running server, with a
session made at start and signed out at the end; the password is never stored.
"""
from __future__ import annotations

import csv
import getpass
import io
import json
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / ".work" / "search-review"
DATA, MARKS = OUT / "data.json", OUT / "marks.json"
CONTAINER, DB = "mm-db", "mm_family"
SERVER = "http://127.0.0.1:8775/api/v1"
PORT = 8797
FLOOR = 0.075  # looked at down to this similarity; the search cut-offs are 0.10 and 0.08
HEAD, SAMPLE = 150, 450  # the first HEAD photos all, then SAMPLE spread evenly over the rest
# The default search filter (backend/api/filters.py build_where with an empty AssetFilter, 2026-12-24).
VISIBLE = ("EXISTS (SELECT 1 FROM asset_files f WHERE f.asset_id = a.id AND (NOT f.in_originals"
           " AND f.source_id IN (SELECT id FROM sources WHERE removed_at IS NULL)) AND f.status = 'present')")


def psql(sql: str, **vars: str) -> list[dict]:
    args = ["docker", "exec", "-i", CONTAINER, "psql", "-U", "postgres", "-d", DB, "-X", "-q",
            "--csv", "-v", "ON_ERROR_STOP=1"]
    for k, v in vars.items():
        args += ["-v", f"{k}={v}"]
    script = "BEGIN READ ONLY;\n" + sql + "\nCOMMIT;\n"
    out = subprocess.run(args, input=script, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return list(csv.DictReader(io.StringIO(out)))


def build() -> None:
    model = psql("SELECT id FROM ai_models WHERE kind = 'embedding' AND is_active;")[0]["id"]
    keys = [r["query_key"] for r in psql(
        "SELECT query_key FROM query_embeddings WHERE model_id = :'m' ORDER BY last_used_at DESC;", m=model)]
    searches = []
    for key in keys:
        rows = psql(
            "SELECT a.id, round((1 - (e.embedding::halfvec(768) <=> q.e))::numeric, 4) AS sim,"
            " to_char(a.taken_at, 'YYYY-MM-DD') AS taken"
            " FROM asset_embeddings e JOIN assets a ON a.id = e.asset_id,"
            " (SELECT embedding::halfvec(768) AS e FROM query_embeddings WHERE model_id = :'m' AND query_key = :'k') q"
            f" WHERE e.model_id = :'m' AND {VISIBLE}"
            f" AND 1 - (e.embedding::halfvec(768) <=> q.e) >= {FLOOR}"
            " ORDER BY e.embedding::halfvec(768) <=> q.e;", m=model, k=key)
        found = [[int(r["id"]), float(r["sim"]), r["taken"]] for r in rows]
        strong = sum(1 for i in found if i[1] >= 0.10)
        weak = sum(1 for i in found if 0.08 <= i[1] < 0.10)
        rest = found[HEAD:]
        step = max(1, len(rest) / SAMPLE)
        picked = list(range(min(HEAD, len(found)))) + [HEAD + int(j * step) for j in range(min(SAMPLE, len(rest)))]
        items = [[found[r][0], found[r][1], found[r][2], r + 1] for r in picked]  # id, sim, date, rank
        searches.append({"query": key, "strong": strong, "weak": weak, "total": len(found), "items": items})
        print(f"{key!r:24} strong {strong:6}  weak {weak:6}  from 0.075 {len(found):6}  shown {len(items)}")
    OUT.mkdir(parents=True, exist_ok=True)
    DATA.write_text(json.dumps({"model_id": int(model), "floor": FLOOR, "searches": searches}), encoding="utf-8")
    print(f"written {DATA}")


def api(method: str, path: str, token: str | None = None, body: dict | None = None):
    req = urllib.request.Request(SERVER + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    return urllib.request.urlopen(req, timeout=30)


PAGE = (Path(__file__).with_name("search_review.html"))


def serve() -> None:
    if not DATA.exists():
        sys.exit(f"{DATA} is missing; run 'build' first.")
    user = input("Username: ").strip()
    password = getpass.getpass("Password: ")
    try:
        token = json.load(api("POST", "/auth/login", body={
            "username": user, "password": password, "client_name": "Search review (PC)"}))["token"]
    except urllib.error.HTTPError as e:
        sys.exit(f"Sign-in failed ({e.code}).")
    del password
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # quiet
            pass

        def send(self, code: int, ctype: str, data: bytes, cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", cache)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/":
                return self.send(200, "text/html; charset=utf-8", PAGE.read_bytes())
            if self.path == "/data.json":
                return self.send(200, "application/json", DATA.read_bytes())
            if self.path == "/marks.json":
                return self.send(200, "application/json", MARKS.read_bytes() if MARKS.exists() else b"{}")
            if self.path.startswith("/thumb/") and self.path[7:].isdigit():
                try:
                    r = api("GET", f"/assets/{int(self.path[7:])}/image?variant=thumb", token)
                    return self.send(200, r.headers.get("Content-Type", "image/webp"), r.read(), "private, max-age=86400")
                except urllib.error.HTTPError as e:
                    return self.send(e.code, "text/plain", b"")
            self.send(404, "text/plain", b"")

        def do_POST(self):
            if self.path != "/marks.json":
                return self.send(404, "text/plain", b"")
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            json.loads(body)  # must be JSON
            with lock:
                MARKS.write_bytes(body)
            self.send(204, "text/plain", b"")

    httpd = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    url = f"http://127.0.0.1:{PORT}/"
    print(f"Review page: {url}  (Ctrl+C here when done; marks are saved as you go)")
    webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        try:
            api("POST", "/auth/logout", token, {})
        except Exception:
            pass
        print("Signed out.")


if __name__ == "__main__":
    {"build": build, "serve": serve}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
