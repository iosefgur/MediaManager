"""The invented library of the "Faces in videos" scenarios (test_video_face_scenarios.py;
docs/architecture.md, "Faces in videos", "Search scenarios"). Everything is made up: folder, file and
person names, dates, vectors. No real photo or video is used. All on 2024-07-01.

  Folder "Pier Notes"
    k1   photo  14:00   Tove (confirmed)
    kv1  video  14:20   (nearby: k1 -> the guess "probably Tove")
    k3   photo  16:00   an unnamed face, in group G
    k4   photo  16:05   an unnamed face, in group G
    [Originals]/kv4  hidden video 14:20, a confirmed face of Ulf
  Folder "Kite Field"
    kv2  video  09:00   a confirmed face of Ulf (Ulf is in no photo)
    kv3  video  09:30   a suggested face of Tove
    kv5  video  09:40   an undecided face, never in a group
"""

from __future__ import annotations

from datetime import datetime
from unittest import mock

from sqlalchemy import text

from backend.api.tests import search_world as sw
from backend.api.tests.aihelp import FACE_MODEL, lit, make_cluster, make_face, make_model, unit
from backend.api.tests.test_assets import asset as image_asset
from backend.api.tests.video_people_world import run_rule
from backend.api.tests.video_world import video_asset

FOLDERS = ["Pier Notes", "Kite Field"]
TOVE, ULF = "Tove Larkin", "Ulf Brandt"
DAY = (2024, 7, 1)
LIBRARY = {  # key -> (path, kind, time of day)
    "k1": ("Pier Notes/k1.jpg", "image", (14, 0)),
    "kv1": ("Pier Notes/kv1.mp4", "video", (14, 20)),
    "k3": ("Pier Notes/k3.jpg", "image", (16, 0)),
    "k4": ("Pier Notes/k4.jpg", "image", (16, 5)),
    "kv4": ("Pier Notes/[Originals]/kv4.mp4", "video", (14, 20)),
    "kv2": ("Kite Field/kv2.mp4", "video", (9, 0)),
    "kv3": ("Kite Field/kv3.mp4", "video", (9, 30)),
    "kv5": ("Kite Field/kv5.mp4", "video", (9, 40)),
}


async def add_video_face(engine, asset_id, model, *, ms=1000, track=0, vec=None, person=None, status="none",
                         user=None, match=None, box=(0.2, 0.2, 0.3, 0.3)) -> int:
    async with engine.begin() as conn:
        return (await conn.execute(text(
            "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track,"
            " person_id, person_status, match_score, decided_by, decided_at)"
            " VALUES (:a, :m, :x, :y, :w, :h, 0.9, CAST(:e AS vector), :ms, :t, :p, :st, :mt, :u,"
            " CASE WHEN CAST(:u AS bigint) IS NULL THEN NULL ELSE now() END) RETURNING id"),
            {"a": asset_id, "m": model, "x": box[0], "y": box[1], "w": box[2], "h": box[3],
             "e": lit(vec or unit(512, (7, 1.0))), "ms": ms, "t": track, "p": person, "st": status, "mt": match,
             "u": user})).scalar_one()


async def build(engine, users) -> sw.World:
    with mock.patch.object(sw, "FOLDERS", FOLDERS):
        await sw.reset_library(engine)
    w = sw.World(ann=users["ann"][0])
    async with engine.begin() as conn:
        w.root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
    w.face_model = await make_model(engine, "face", FACE_MODEL)
    async with engine.begin() as conn:
        for name in (TOVE, ULF):
            w.persons[name] = (await conn.execute(
                text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
                {"n": name, "u": w.ann})).scalar_one()
    for key, (path, kind, tod) in LIBRARY.items():
        async with engine.begin() as conn:
            fid = await sw._folder(conn, w, path.rpartition("/")[0])
            name = path.rpartition("/")[2]
            taken = datetime(*DAY, *tod)
            if kind == "video":
                aid, _ = await video_asset(conn, fid, name, taken)
            else:
                aid, _ = await image_asset(conn, fid, name, taken)
            w.ids[key], w.paths[aid] = aid, path
    m, ann = w.face_model, w.ann
    await make_face(engine, w.ids["k1"], m, unit(512, (1, 1.0)), person=w.persons[TOVE], status="confirmed", user_id=ann)
    cluster = await make_cluster(engine, m)
    await make_face(engine, w.ids["k3"], m, unit(512, (2, 1.0)), cluster=cluster)
    await make_face(engine, w.ids["k4"], m, unit(512, (2, 1.0), (3, 0.1)), cluster=cluster)
    await add_video_face(engine, w.ids["kv4"], m, person=w.persons[ULF], status="confirmed", user=ann)
    await add_video_face(engine, w.ids["kv2"], m, person=w.persons[ULF], status="confirmed", user=ann)
    await add_video_face(engine, w.ids["kv3"], m, person=w.persons[TOVE], status="suggested", match=0.7)
    await add_video_face(engine, w.ids["kv5"], m, vec=unit(512, (2, 1.0), (3, 0.05)))
    await run_rule(engine)
    return w


async def reset(engine) -> None:
    with mock.patch.object(sw, "FOLDERS", FOLDERS):
        await sw.reset_library(engine)
