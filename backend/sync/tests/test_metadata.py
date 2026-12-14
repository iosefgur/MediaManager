from __future__ import annotations

import io
from datetime import datetime

import pytest
from sqlalchemy import text

from backend.sync import metadata as m
from backend.sync.library import open_readonly
from backend.sync.metadata import read_metadata, store_metadata

from .conftest import make_image, rows, scalar

NOW = datetime(2026, 6, 1, 12, 0, 0)


def gps(lat, lat_ref, lon, lon_ref, **extra):
    def dms(v):
        d = int(v)
        mi = int((v - d) * 60)
        s = round(((v - d) * 60 - mi) * 60, 4)
        return (d, mi, s)

    return {1: lat_ref, 2: dms(lat), 3: lon_ref, 4: dms(lon), **extra}


def read(path, rel, settings):
    with open_readonly(settings, rel) as f:
        return read_metadata(f, rel, now=NOW)


def test_exif_date_gps_camera(settings):
    p = settings.library_root / "2020" / "05" / "17" / "IMG_1.jpg"
    make_image(
        p,
        1,
        size=(60, 40),
        exif={0x010F: "Canon", 0x0110: "EOS 5D", 0x0112: 6, 0x9003: "2020:05:17 14:22:11"},
        gps=gps(32.0853, "N", 34.7818, "E"),
    )
    md = read(p, "2020/05/17/IMG_1.jpg", settings)
    assert md.readable and (md.width, md.height) == (40, 60)  # orientation 6 swaps
    assert (md.camera_make, md.camera_model, md.orientation) == ("Canon", "EOS 5D", 6)
    by = {d.source: d for d in md.dates}
    assert by["exif"].taken_at == datetime(2020, 5, 17, 14, 22, 11) and by["exif"].precision == "second"
    assert by["folder"].precision == "day" and by["folder"].taken_at == datetime(2020, 5, 17)
    assert md.locations[0].source == "exif_gps"
    assert md.locations[0].lat == pytest.approx(32.0853, abs=1e-3) and md.locations[0].lon == pytest.approx(
        34.7818, abs=1e-3
    )


def test_southern_and_western_hemispheres():
    pos = m.parse_gps_ifd(gps(33.5, "S", 18.25, "W"))
    assert pos[0] < 0 and pos[1] < 0


@pytest.mark.parametrize(
    "block",
    [
        {},  # empty block
        {1: "N", 2: (0, 0, 0), 3: "E", 4: (0, 0, 0)},  # 0,0
        {1: "N", 2: (91, 0, 0), 3: "E", 4: (10, 0, 0)},  # out of range
        {1: "N", 2: (32, 0, 0), 3: "E", 4: (10, 0, 0), 9: "V"},  # void
        {1: "N", 2: (32, 0, float("nan")), 3: "E", 4: (10, 0, 0)},
        {1: "X", 2: (32, 0, 0), 3: "E", 4: (10, 0, 0)},  # bad reference
        {1: "N", 2: (32, 90, 0), 3: "E", 4: (10, 0, 0)},  # minutes out of range
        {0: b"\x02\x02\x00\x00"},  # version only (Canon, Nikon)
    ],
)
def test_unknown_gps(block):
    assert m.parse_gps_ifd(block) is None


def test_zero_gps_in_file_gives_no_claim(settings):
    p = settings.library_root / "2020" / "z.jpg"
    make_image(p, 2, gps={1: "N", 2: (0, 0, 0), 3: "E", 4: (0, 0, 0)})
    assert read(p, "2020/z.jpg", settings).locations == []


@pytest.mark.parametrize(
    "value",
    [
        "0000:00:00 00:00:00",
        "    :  :     :  :  ",
        "2020:13:01 00:00:00",
        "2020:02:30 10:00:00",
        "garbage",
        None,
        5,
        b"\xff\xfe",
    ],
)
def test_malformed_exif_dates_are_unknown(value):
    assert m.parse_exif_datetime(value) is None


def test_implausible_dates():
    assert not m.plausible(datetime(1989, 12, 31), NOW)
    assert not m.plausible(datetime(2027, 1, 1), NOW)
    assert m.plausible(datetime(2026, 6, 1), NOW)
    assert m.looks_like_clock_reset(datetime(2002, 1, 1, 0, 5), 2015)
    assert not m.looks_like_clock_reset(datetime(2015, 1, 1, 0, 5), 2015)  # New Year in the right year
    assert not m.looks_like_clock_reset(datetime(2002, 1, 1, 0, 5), None)  # nothing contradicts it
    assert not m.looks_like_clock_reset(datetime(2016, 1, 1, 0, 5), 2015)  # New Year's night of the folder


def test_clock_reset_and_future_dates_in_files(settings):
    a = settings.library_root / "2015" / "a.jpg"
    make_image(a, 3, exif={0x9003: "2002:01:01 00:00:12"})
    assert [d.source for d in read(a, "2015/a.jpg", settings).dates] == ["folder"]
    b = settings.library_root / "2015" / "b.jpg"
    make_image(b, 4, exif={0x9003: "2031:03:03 10:00:00"})
    assert "exif" not in [d.source for d in read(b, "2015/b.jpg", settings).dates]
    c = settings.library_root / "2015" / "c.jpg"
    make_image(c, 5, exif={0x9003: "1970:01:01 00:00:00"})
    assert "exif" not in [d.source for d in read(c, "2015/c.jpg", settings).dates]


def test_file_name_dates():
    f = m.date_from_file_name
    assert f("IMG_20200517_142211.jpg") == (datetime(2020, 5, 17, 14, 22, 11), "second")
    assert f("PXL_20200517_142211123.jpg") == (datetime(2020, 5, 17, 14, 22, 11), "second")
    assert f("2020-05-17 14.22.jpg") == (datetime(2020, 5, 17, 14, 22), "minute")
    assert f("WhatsApp Image 2020-05-17 at 14.22.11.jpeg")[0] == datetime(2020, 5, 17, 14, 22, 11)
    assert f("IMG_20200517.jpg") == (datetime(2020, 5, 17), "day")
    assert f("IMG_20201317.jpg") is None
    assert f("DSC_12345678.jpg") is None
    assert f("IMG_1234.jpg") is None


def test_folder_dates():
    f = lambda p: m.date_from_folders(p, NOW)  # noqa: E731
    assert f("2020/a.jpg") == (datetime(2020, 1, 1), "year")
    assert f("2020/05/a.jpg") == (datetime(2020, 5, 1), "month")
    assert f("2020/05/17/a.jpg") == (datetime(2020, 5, 17), "day")
    assert f("2020/05/17/[Originals]/a.jpg") == (datetime(2020, 5, 17), "day")
    assert f("2020/05/31x/a.jpg") == (datetime(2020, 5, 1), "month")
    assert f("2020/02/31/a.jpg") == (datetime(2020, 2, 1), "month")
    assert f("2020/Trip to Rome/a.jpg") == (datetime(2020, 1, 1), "year")
    assert f("2020/2020-07-04 Fireworks/a.jpg") == (datetime(2020, 7, 4), "day")
    assert f("2020/04.07.2020 Party/a.jpg") == (datetime(2020, 7, 4), "day")
    assert f("2020/10 days/a.jpg") == (datetime(2020, 1, 1), "year")


def test_xmp_safe_parsing():
    good = b"""<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
      <rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" xmlns:xmp="http://ns.adobe.com/xap/1.0/"
        xmp:CreateDate="2019-08-09T10:11:12+03:00" exif:GPSLatitude="32,5.118N" exif:GPSLongitude="34,46.908E"/>
      </rdf:RDF></x:xmpmeta>"""
    props = m.parse_xmp(good)
    claim = m._xmp_dates(props)
    assert claim.taken_at == datetime(2019, 8, 9, 10, 11, 12) and claim.utc_offset_minutes == 180
    assert m._xmp_gps_coordinate(props[f"{m.NS_EXIF}|GPSLatitude"]) == pytest.approx(32.0853, abs=1e-3)
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]><x:xmpmeta xmlns:x="adobe:ns:meta/">&b;</x:xmpmeta>'
    assert m.parse_xmp(bomb) == {}
    ext = b'<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><x:xmpmeta xmlns:x="adobe:ns:meta/">&e;</x:xmpmeta>'
    assert m.parse_xmp(ext) == {}
    assert m.parse_xmp(b"<x:xmpmeta" + b"A" * (m.MAX_XMP_BYTES + 1)) == {}
    assert m.parse_xmp(b"<x:xmpmeta><broken") == {}
    assert m.parse_xmp(None) == {}


def test_xmp_dates_in_image(settings):
    p = settings.library_root / "2019" / "x.jpg"
    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:CreateDate="2019-08"/></rdf:RDF></x:xmpmeta>'
    )
    make_image(p, 6, xmp=xmp)
    md = read(p, "2019/x.jpg", settings)
    d = {c.source: c for c in md.dates}
    assert d["xmp"].precision == "month" and d["xmp"].taken_at == datetime(2019, 8, 1)


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not an image at all",
        b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00garbage",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 20,
    ],
)
def test_damaged_files_never_raise(content):
    md = read_metadata(io.BytesIO(content), "2020/05/17/a.jpg", now=NOW)
    assert not md.readable
    assert [d.source for d in md.dates] == ["folder"]  # the folder still says something


def test_truncated_exif_does_not_crash(settings):
    p = settings.library_root / "2020" / "t.jpg"
    make_image(p, 7, exif={0x9003: "2020:05:17 14:22:11"})
    data = p.read_bytes()
    p.write_bytes(data[:60])
    md = read(p, "2020/t.jpg", settings)
    assert md.dates and md.dates[-1].source == "folder"


def test_reading_does_not_change_the_original(settings):
    from .conftest import file_state

    p = settings.library_root / "2020" / "r.jpg"
    make_image(p, 8, exif={0x9003: "2020:05:17 14:22:11"})
    before = file_state(settings.library_root)
    read(p, "2020/r.jpg", settings)
    assert file_state(settings.library_root) == before


pytestmark_db = pytest.mark.asyncio


@pytest.mark.asyncio
async def test_store_is_idempotent_and_respects_decisions(engine, settings, user_id):
    async with engine.begin() as c:
        aid = (
            await c.execute(
                text(
                    "INSERT INTO assets (content_hash, byte_size, mime_type) VALUES (sha256('x'), 5, 'image/jpeg') RETURNING id"
                )
            )
        ).scalar_one()
    md = m.Metadata(
        width=10,
        height=20,
        orientation=1,
        readable=True,
        dates=[
            m.DateClaim("exif", datetime(2020, 5, 17, 14, 22, 11), "second"),
            m.DateClaim("folder", datetime(2020, 5, 1), "month"),
        ],
        locations=[m.LocationClaim("exif_gps", 32.0, 34.0)],
    )
    async with engine.begin() as c:
        await store_metadata(c, aid, md)
    a = (await rows(engine, "SELECT * FROM assets WHERE id = :i", i=aid))[0]
    assert a["taken_source"] == "exif" and a["lat"] == 32.0 and a["metadata_at"] is not None
    rev = a["revision"]
    async with engine.begin() as c:
        await store_metadata(c, aid, md)
    assert (await scalar(engine, "SELECT revision FROM assets WHERE id = :i", i=aid)) == rev
    # A person rejects the GPS position; a later extraction must not bring it back or fail.
    async with engine.begin() as c:
        await c.execute(
            text(
                "UPDATE asset_locations SET status = 'rejected', decided_by = :u, decided_at = clock_timestamp() WHERE asset_id = :a"
            ),
            {"u": user_id, "a": aid},
        )
    md.locations = [m.LocationClaim("exif_gps", 33.0, 35.0)]
    async with engine.begin() as c:
        await store_metadata(c, aid, md)
    assert (await scalar(engine, "SELECT lat FROM asset_locations WHERE asset_id = :a", a=aid)) == 32.0
    assert (
        await scalar(engine, "SELECT status FROM asset_locations WHERE asset_id = :a", a=aid)
    ) == "rejected"
    # The exif claim disappears (now implausible): the folder claim takes over.
    md.dates = [m.DateClaim("folder", datetime(2020, 5, 1), "month")]
    md.locations = []
    async with engine.begin() as c:
        await store_metadata(c, aid, md)
    assert (await scalar(engine, "SELECT taken_source FROM assets WHERE id = :i", i=aid)) == "folder"


# ---------------------------------------------------------------- date rules: creation only, folder guard


def test_modification_date_alone_is_no_date(settings):
    p = settings.library_root / "2012" / "m.jpg"
    make_image(p, 20, exif={0x0132: "2012:02:01 20:09:34"})  # IFD0 DateTime: last saved
    assert [d.source for d in read(p, "2012/m.jpg", settings).dates] == ["folder"]
    q = settings.library_root / "2012" / "x.jpg"
    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:ModifyDate="2012-02-01T20:09:34"'
        b' xmp:MetadataDate="2012-02-01T20:09:34"/></rdf:RDF></x:xmpmeta>'
    )
    make_image(q, 21, xmp=xmp)
    assert [d.source for d in read(q, "2012/x.jpg", settings).dates] == ["folder"]


def test_digitized_date_needs_a_camera(settings):
    scan = settings.library_root / "2012" / "s.jpg"
    make_image(scan, 22, exif={0x9004: "2012:02:01 20:09:34"})  # a scanner's time
    assert "exif" not in [d.source for d in read(scan, "2012/s.jpg", settings).dates]
    cam = settings.library_root / "2012" / "c.jpg"
    make_image(cam, 23, exif={0x0110: "EOS 5D", 0x9004: "2012:02:01 20:09:34"})
    by = {d.source: d for d in read(cam, "2012/c.jpg", settings).dates}
    assert by["exif"].taken_at == datetime(2012, 2, 1, 20, 9, 34)
    # The original date wins over the digitized one.
    both = settings.library_root / "2012" / "b.jpg"
    make_image(both, 24, exif={0x0110: "EOS 5D", 0x9003: "2012:01:31 10:00:00", 0x9004: "2012:02:01 20:09:34"})
    assert {d.source: d for d in read(both, "2012/b.jpg", settings).dates}["exif"].taken_at == datetime(
        2012, 1, 31, 10, 0, 0
    )


def test_folder_wins_over_a_later_file_date(settings):
    p = settings.library_root / "1997" / "Wedding_30_aug" / "w.jpg"
    make_image(p, 25, exif={0x9003: "2012:02:01 20:09:34"})
    d = read(p, "1997/Wedding_30_aug/w.jpg", settings).dates
    assert [(c.source, c.taken_at, c.precision) for c in d] == [("folder", datetime(1997, 1, 1), "year")]
    # A file name date and an xmp date after the folder are dropped the same way.
    n = settings.library_root / "1997" / "08" / "IMG_20120201_200934.jpg"
    make_image(n, 26)
    assert [c.source for c in read(n, "1997/08/IMG_20120201_200934.jpg", settings).dates] == ["folder"]
    # A day folder is as strict as a year folder.
    q = settings.library_root / "2020" / "05" / "17" / "q.jpg"
    make_image(q, 27, exif={0x9003: "2020:09:01 10:00:00"})
    assert [c.source for c in read(q, "2020/05/17/q.jpg", settings).dates] == ["folder"]


def test_dates_inside_or_just_after_the_folder_stay(settings):
    p = settings.library_root / "2020" / "05" / "17" / "IMG_1.jpg"
    make_image(p, 28, exif={0x0110: "EOS 5D", 0x9003: "2020:05:17 14:22:11"})
    by = {d.source: d for d in read(p, "2020/05/17/IMG_1.jpg", settings).dates}
    assert by["exif"].taken_at == datetime(2020, 5, 17, 14, 22, 11) and "folder" in by
    # Earlier than the folder is allowed (an old photo filed later); so is New Year after midnight.
    early = settings.library_root / "2020" / "e.jpg"
    make_image(early, 29, exif={0x9003: "2018:06:01 10:00:00"})
    assert "exif" in [c.source for c in read(early, "2020/e.jpg", settings).dates]
    ny = settings.library_root / "2020" / "12" / "31" / "n.jpg"
    make_image(ny, 30, exif={0x9003: "2021:01:01 00:30:00"})
    assert "exif" in [c.source for c in read(ny, "2020/12/31/n.jpg", settings).dates]
    assert m.after_folder_period(datetime(2021, 1, 14), datetime(2020, 1, 1), "year") is False
    assert m.after_folder_period(datetime(2021, 1, 15), datetime(2020, 1, 1), "year") is True
    assert m.after_folder_period(datetime(2021, 1, 14), datetime(2020, 12, 1), "month") is False
    assert m.after_folder_period(datetime(2021, 1, 15), datetime(2020, 12, 1), "month") is True


@pytest.mark.asyncio
async def test_rescan_removes_the_old_wrong_claim_and_keeps_human_dates(engine, settings, user_id):
    from backend.sync.redate import requeue
    from backend.sync.scanner import ScanOptions, scan_library

    rel = "1997/Wedding_30_aug/w.jpg"
    p = make_image(settings.library_root / rel, 31, exif={0x9003: "2012:02:01 20:09:34"})
    await scan_library(engine, settings, options=ScanOptions(quiet_seconds=0))
    aid = await scalar(engine, "SELECT id FROM assets")
    # State left by the old rules: an exif claim for 2012 that won.
    async with engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO asset_dates (asset_id, source, taken_at, precision)"
                " VALUES (:a, 'exif', '2012-02-01 20:09:34', 'second')"
            ),
            {"a": aid},
        )
    assert await scalar(engine, "SELECT extract(year FROM taken_at) FROM assets") == 2012
    assert await requeue(engine) == 1
    assert await requeue(engine, asset_id=aid) == 1  # same job, deduplicated
    async with engine.begin() as c:
        await store_metadata(c, aid, read(p, rel, settings))
    assert await scalar(engine, "SELECT taken_source FROM assets") == "folder"
    assert await scalar(engine, "SELECT extract(year FROM taken_at) FROM assets") == 1997
    assert await scalar(engine, "SELECT count(*) FROM asset_dates WHERE source = 'exif'") == 0
    # A person's date stays through another extraction.
    async with engine.begin() as c:
        await c.execute(
            text(
                "INSERT INTO asset_dates (asset_id, source, taken_at, precision, status, decided_by, decided_at)"
                " VALUES (:a, 'human', '1997-08-30', 'day', 'confirmed', :u, clock_timestamp())"
            ),
            {"a": aid, "u": user_id},
        )
        await store_metadata(c, aid, read(p, rel, settings))
    assert await scalar(engine, "SELECT taken_source FROM assets") == "human"
    assert await scalar(engine, "SELECT count(*) FROM asset_dates WHERE source = 'human'") == 1
