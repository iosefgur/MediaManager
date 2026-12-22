"""Video helpers for the API tests: video rows, and the small invented library of the video search
scenarios (test_video_scenarios.py). Everything here is made up; no real photo or video is used.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from datetime import datetime
from unittest import mock

from sqlalchemy import text

from backend.api.tests import search_world as sw
from backend.api.tests.test_assets import asset as image_asset

VIDEO_SUFFIXES = (".mp4", ".mov")


async def video_asset(conn, folder_id, name, taken=None, precision="second", status="present",
                      duration_ms=42_000, orientation=1, size=100, mime="video/mp4", content_hash=None,
                      video_codec="h264", audio_codec="aac", previews=False):
    """A video and one file of it; like `test_assets.asset`, with the video columns. -> (id, hash)."""
    h = content_hash or os.urandom(32)
    aid = (
        await conn.execute(
            text(
                "INSERT INTO assets (content_hash, byte_size, mime_type, asset_type, duration_ms, video_codec,"
                " audio_codec, orientation, width, height, previews_at)"
                " VALUES (:h, :s, :m, 'video', :d, :vc, :ac, :o, 1920, 1080,"
                " CASE WHEN :pv THEN now() END) RETURNING id"
            ),
            {"h": h, "s": size, "m": mime, "d": duration_ms, "vc": video_codec, "ac": audio_codec,
             "o": orientation, "pv": previews},
        )
    ).scalar_one()
    await conn.execute(
        text(
            "INSERT INTO asset_files (asset_id, folder_id, folder_path, file_name, byte_size, mtime_ns, status,"
            " missing_since) SELECT :a, f.id, f.relative_path, :n, :s, 1, :st,"
            " CASE WHEN CAST(:st AS text) = 'missing' THEN now() END FROM folders f WHERE f.id = :f"
        ),
        {"a": aid, "f": folder_id, "n": name, "st": status, "s": size},
    )
    if taken:
        await conn.execute(
            text("INSERT INTO asset_dates (asset_id, source, taken_at, precision) VALUES (:a, 'video_tags', :t, :p)"),
            {"a": aid, "t": taken, "p": precision},
        )
    return aid, h


# ---- the library of the video search scenarios

Ph = sw.Ph


def d(y, m, day):
    return datetime(y, m, day, 10, 0)


ORLA = sw.ORLA
PHOTOS = [
    Ph("p1", "Wharf Days/IMG-7001.jpg", d(2020, 6, 1), tags=("Tide Pool",), people=(ORLA,), emb={"kelp": .02}),
    Ph("p2", "Wharf Days/IMG-7002.jpg", d(2020, 6, 2), tags=("Tide Pool",)),
    Ph("p3", "Wharf Days/IMG-7003.jpg", d(2020, 6, 3), emb={"kelp": .6}),
    Ph("v1", "Wharf Days/low_tide.mp4", d(2020, 6, 4), tags=("Tide Pool",)),
    Ph("p4", "Reel Shelf/IMG-7004.jpg", d(2021, 1, 1)),
    Ph("v2", "Reel Shelf/pelican_dive.mov", d(2021, 2, 1)),
    Ph("v3", "Reel Shelf/dune_walk.mp4", None, place="Brindle Cove"),
    Ph("v4", "Reel Shelf/[Originals]/ghost_reel.mp4", d(2021, 3, 1), tags=("Tide Pool",)),  # hidden original
    Ph("v5", "Reel Shelf/lost_reel.mp4", d(2021, 4, 1), tags=("Tide Pool",), status="missing"),
]
VIDEO_KEYS = {"v1", "v2", "v3", "v4", "v5"}


async def _asset(conn, folder_id, name, taken=None, **kw):
    if name.lower().endswith(VIDEO_SUFFIXES):
        mime = "video/quicktime" if name.lower().endswith(".mov") else "video/mp4"
        return await video_asset(conn, folder_id, name, taken, status=kw.get("status", "present"), mime=mime)
    return await image_asset(conn, folder_id, name, taken, **kw)


@contextmanager
def video_library_constants():
    """Make `search_world.build` build this library instead of the one of the search scenarios."""
    with mock.patch.multiple(
        sw,
        PHOTOS=PHOTOS,
        PLACES={"Brindle Cove": None},
        SETS={},
        CLUSTERS={},
        FOLDERS=["Wharf Days", "Reel Shelf"],
        AXES={"kelp": 0},
        PEOPLE=[ORLA, sw.ORLY],  # build merges Orly Fenn into Orla
        asset=_asset,
    ):
        yield
