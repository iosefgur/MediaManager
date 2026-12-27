"""The invented library of the "People in videos" scenarios (test_video_people_scenarios.py and
test_video_people.py; docs/architecture.md, "People in videos", "Search scenarios"). Everything is made
up: folder, file and person names, dates, positions. No real photo or video is used.

All on 2024-06-01 (a second precision date has a time of day, a folder date has none).

  Folder "Harbour Steps"
    h1   photo   14:00     Orla                 GPS A
    h2   photo   14:10     Orla and Bram        GPS 240 m north of A
    hv1  video   14:20                          (nearby: h1, h2)
    hv2  video   14:40:01                       (h2 is 30:01 away: nobody)
    hv3  video   14:40:00                       (h2 is exactly 30:00 away: inside)
    hv4  video   dated by the folder only (day precision): no nearby photos
    [Originals]/h3  hidden photo 14:20, Cass
  Folder "Quay Walk"
    qv1  video   14:05, no photo in its folder
  Folder "Lantern Row"
    l1   photo   09:00     Orla                 GPS B
    l2   photo   09:05                          GPS 5.5 km north of B
    lv1  video   09:10     (nearby: l1, l2: people yes, the places disagree)
"""

from __future__ import annotations

from datetime import datetime
from unittest import mock

from sqlalchemy import text

from backend.api.tests import search_world as sw
from backend.api.tests.aihelp import FACE_MODEL, make_face, make_model, unit
from backend.api.tests.test_assets import asset as image_asset
from backend.api.tests.video_world import video_asset

FOLDERS = ["Harbour Steps", "Quay Walk", "Lantern Row"]
ORLA, BRAM, CASS = "Orla Fenwick", "Bram Voss", "Cass Hale"
DAY = (2024, 6, 1)
A = (32.0, 34.0)
H2 = (32.00217, 34.0)  # 240 m north of A
B = (31.0, 35.0)
L2 = (31.04974, 35.0)  # 5.5 km north of B

# key -> (relative path, kind, time of day or None, precision, people, GPS)
LIBRARY = {
    "h1": ("Harbour Steps/h1.jpg", "image", (14, 0, 0), "second", (ORLA,), A),
    "h2": ("Harbour Steps/h2.jpg", "image", (14, 10, 0), "second", (ORLA, BRAM), H2),
    "hv1": ("Harbour Steps/hv1.mp4", "video", (14, 20, 0), "second", (), None),
    "hv2": ("Harbour Steps/hv2.mp4", "video", (14, 40, 1), "second", (), None),
    "hv3": ("Harbour Steps/hv3.mp4", "video", (14, 40, 0), "second", (), None),
    "hv4": ("Harbour Steps/hv4.mp4", "video", (0, 0, 0), "day", (), None),
    "h3": ("Harbour Steps/[Originals]/h3.jpg", "image", (14, 20, 0), "second", (CASS,), None),
    "qv1": ("Quay Walk/qv1.mp4", "video", (14, 5, 0), "second", (), None),
    "l1": ("Lantern Row/l1.jpg", "image", (9, 0, 0), "second", (ORLA,), B),
    "l2": ("Lantern Row/l2.jpg", "image", (9, 5, 0), "second", (), L2),
    "lv1": ("Lantern Row/lv1.mp4", "video", (9, 10, 0), "second", (), None),
}


async def build(engine, users) -> sw.World:
    """Build the library, then run `borrow_from_photos(NULL)` once. -> a `search_world.World`."""
    with mock.patch.object(sw, "FOLDERS", FOLDERS):
        await sw.reset_library(engine)
    w = sw.World(ann=users["ann"][0])
    async with engine.begin() as conn:
        w.root = (await conn.execute(text("SELECT id FROM folders WHERE parent_id IS NULL"))).scalar_one()
    w.face_model = await make_model(engine, "face", FACE_MODEL)
    async with engine.begin() as conn:
        for name in (ORLA, BRAM, CASS):
            w.persons[name] = (await conn.execute(
                text("INSERT INTO persons (name, created_by) VALUES (:n, :u) RETURNING id"),
                {"n": name, "u": w.ann})).scalar_one()
    face_n = 0
    for key, (path, kind, tod, precision, people, gps) in LIBRARY.items():
        async with engine.begin() as conn:
            parent = path.rpartition("/")[0]
            fid = await sw._folder(conn, w, parent)
            name = path.rpartition("/")[2]
            taken = datetime(*DAY, *tod)
            if kind == "video":
                aid, _ = await video_asset(conn, fid, name, taken, precision=precision)
            else:
                aid, _ = await image_asset(conn, fid, name, taken, precision=precision,
                                           lat=None if gps is None else gps[0], lon=None if gps is None else gps[1])
            w.ids[key], w.paths[aid] = aid, path
        for who in people:
            face_n += 1
            await make_face(engine, aid, w.face_model, unit(512, (face_n % 512, 1.0)),
                            box=(0.1 * (face_n % 5), 0.1, 0.05, 0.05), person=w.persons[who],
                            status="confirmed", user_id=w.ann)
    await run_rule(engine)
    return w


async def run_rule(engine, videos=None):
    """`borrow_from_photos`, as the job runs it. -> [(asset_id, person_id, aspect)]."""
    async with engine.begin() as conn:
        rows = await conn.execute(text("SELECT asset_id, person_id, aspect FROM borrow_from_photos(CAST(:v AS bigint[]))"),
                                  {"v": videos})
        return [tuple(r) for r in rows]


async def reset(engine) -> None:
    with mock.patch.object(sw, "FOLDERS", FOLDERS):
        await sw.reset_library(engine)
