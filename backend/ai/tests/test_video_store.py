"""Storing `detect_video_faces`: faces again with time, tracks, crops, video_faces_at, groups. Synthetic data."""

import pytest
from sqlalchemy import text

from backend.ai.store import (
    check_video_faces,
    match_video_faces,
    store_clusters,
    store_detect_video_faces,
)
from backend.ai.tests.helpers import (
    face_model,
    face_row,
    make_asset,
    make_face,
    make_person,
    make_user,
    new_seed,
    rand_vec,
    sample_faces,
)
from backend.ai.vectors import ResultInvalid

FRAMES = [{"ms": 1000, "width": 640, "height": 480}, {"ms": 11000, "width": 640, "height": 480},
          {"ms": 21000, "width": 640, "height": 480}, {"ms": 22500, "width": 640, "height": 480}]


def vface(frame, track, box, vec, score=0.9):
    x, y, w, h = box
    return {"frame": frame, "track": track, "box": {"x": x, "y": y, "w": w, "h": h},
            "detection_score": score, "embedding": vec}


def result(*faces, method="tracks-1", read=4):
    return {"job_type": "detect_video_faces", "model": {}, "method": method, "frames_read": read,
            "faces": list(faces)}


def test_match_needs_time_and_overlap():
    old = [(1, 1000, (0.1, 0.1, 0.2, 0.2)), (2, 5000, (0.1, 0.1, 0.2, 0.2))]
    assert match_video_faces(old, [(1900, (0.1, 0.1, 0.2, 0.2))]) == {0: 1}  # within 1 s
    assert match_video_faces(old, [(2100, (0.1, 0.1, 0.2, 0.2))]) == {}  # 1.1 s away
    assert match_video_faces(old, [(1000, (0.6, 0.6, 0.2, 0.2))]) == {}  # no overlap
    # two new faces, one old: the better overlap gets it
    assert match_video_faces(old[:1], [(1000, (0.12, 0.1, 0.2, 0.2)), (1000, (0.1, 0.1, 0.2, 0.2))]) == {1: 1}


def test_result_rules():
    v = rand_vec(1)
    ok = [vface(0, 0, (0.1, 0.1, 0.2, 0.2), v), vface(1, 0, (0.1, 0.1, 0.2, 0.2), v)]
    assert len(check_video_faces(result(*ok), FRAMES)) == 2
    for bad in (
        [vface(9, 0, (0.1, 0.1, 0.2, 0.2), v)],  # frame not in the job
        [vface(0, 0, (0.1, 0.1, 0.2, 0.2), v), vface(0, 0, (0.5, 0.5, 0.2, 0.2), v)],  # one frame, one track
        [vface(i, 0, (0.1, 0.1, 0.2, 0.2), v) for i in range(4)],  # four in a track
        [vface(0, 40000, (0.1, 0.1, 0.2, 0.2), v)],  # track too large
    ):
        with pytest.raises(ResultInvalid):
            check_video_faces(result(*bad), FRAMES)
    near_frames = [FRAMES[2], FRAMES[3]]  # 1.5 s apart: allowed
    assert len(check_video_faces(result(vface(0, 0, (0.1, 0.1, 0.2, 0.2), v),
                                        vface(1, 0, (0.1, 0.1, 0.2, 0.2), v)), near_frames)) == 2
    close = [{"ms": 1000, "width": 1, "height": 1}, {"ms": 1500, "width": 1, "height": 1}]
    with pytest.raises(ResultInvalid):
        check_video_faces(result(vface(0, 0, (0.1, 0.1, 0.2, 0.2), v), vface(1, 0, (0.1, 0.1, 0.2, 0.2), v)), close)


async def test_store_inserts_crops_and_marks_the_video(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        video = await make_asset(conn, video=True)
        crops = []
        res = await store_detect_video_faces(
            conn, video, model,
            result(vface(0, 0, (0.1, 0.1, 0.2, 0.2), rand_vec(new_seed())),
                   vface(1, 0, (0.2, 0.1, 0.2, 0.2), rand_vec(new_seed())),
                   vface(1, 1, (0.6, 0.5, 0.2, 0.2), rand_vec(new_seed()))),
            FRAMES, crop=lambda fid, frame, box: crops.append((fid, frame, box)),
        )
        assert (res.inserted, res.updated, res.deleted) == (3, 0, 0)
        rows = (await conn.execute(text(
            "SELECT video_ms, video_track FROM faces WHERE asset_id = :a ORDER BY video_ms, video_track"),
            {"a": video})).all()
        assert rows == [(1000, 0), (11000, 0), (11000, 1)]
        assert [c[0] for c in crops] == res.face_ids and [c[1] for c in crops] == [0, 1, 1]
        assert (await conn.execute(text("SELECT video_faces_at IS NOT NULL FROM assets WHERE id = :a"),
                                   {"a": video})).scalar_one()
        # the contract's "no faces" is a result too: the mark is set, old undecided faces go
        none = await store_detect_video_faces(conn, video, model, result(), FRAMES)
        assert none.deleted == 3 and sorted(none.deleted_face_ids) == sorted(res.face_ids)


async def test_store_async_crop_and_images_refused(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        video = await make_asset(conn, video=True)
        image = await make_asset(conn)
        seen = []

        async def crop(fid, frame, box):
            seen.append(fid)

        await store_detect_video_faces(conn, video, model, result(vface(0, 0, (0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))),
                                       FRAMES, crop=crop)
        assert len(seen) == 1
        with pytest.raises(ResultInvalid):
            await store_detect_video_faces(conn, image, model, result(), FRAMES)
        with pytest.raises(ResultInvalid):
            await store_detect_video_faces(conn, video, model, result(method=""), FRAMES)


async def test_faces_again_keeps_decisions_and_offsets_tracks(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        other = await make_person(conn, user)
        video = await make_asset(conn, video=True)
        s = new_seed()
        named = await make_face(conn, video, model, rand_vec(s), box=(0.1, 0.1, 0.2, 0.2), video_ms=1000, track=4,
                                person_id=person, status="confirmed", user_id=user)
        plain = await make_face(conn, video, model, rand_vec(s + 1), box=(0.5, 0.1, 0.2, 0.2), video_ms=1000, track=5)
        gone = await make_face(conn, video, model, rand_vec(s + 2), box=(0.1, 0.6, 0.2, 0.2), video_ms=11000, track=6)
        refused = await make_face(conn, video, model, rand_vec(s + 3), box=(0.6, 0.6, 0.2, 0.2), video_ms=21000, track=7)
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
                           {"f": refused, "p": other, "u": user})
        # new run: the named face moved a little (same time), the plain one is found again 0.5 s later at the
        # same place, one face is new; "gone" and nothing at its place; "refused" is not found again.
        res = await store_detect_video_faces(
            conn, video, model,
            result(vface(0, 0, (0.12, 0.1, 0.2, 0.2), rand_vec(s + 10)),
                   vface(1, 1, (0.5, 0.1, 0.2, 0.2), rand_vec(s + 11)),  # frame 1 is at 11 s: no match with `plain`
                   vface(0, 2, (0.7, 0.1, 0.2, 0.2), rand_vec(s + 12))),
            FRAMES,
        )
        assert (res.inserted, res.updated, res.deleted) == (2, 1, 2)  # plain and gone deleted
        assert sorted(res.deleted_face_ids) == sorted([plain, gone])
        kept = await face_row(conn, named)
        assert (kept["person_id"], kept["person_status"], kept["video_ms"]) == (person, "confirmed", 1000)
        assert kept["x"] == pytest.approx(0.12)
        assert (await face_row(conn, refused))["video_ms"] == 21000  # refusal keeps the face
        tracks = (await conn.execute(text(
            "SELECT id, video_track FROM faces WHERE asset_id = :a"), {"a": video})).all()
        by = dict(tracks)
        assert by[refused] == 7                       # untouched
        assert by[named] == 8 + 0                     # offset: past the kept unmatched face (7)
        assert sorted(t for i, t in tracks if i not in (named, refused)) == [9, 10]


async def test_suggestion_queued_for_a_video_with_a_named_person(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        user = await make_user(conn)
        person = await make_person(conn, user)
        await sample_faces(conn, user, person, rand_vec(new_seed()), model)
        video = await make_asset(conn, video=True)
        res = await store_detect_video_faces(
            conn, video, model, result(vface(0, 0, (0.1, 0.1, 0.2, 0.2), rand_vec(new_seed()))), FRAMES)
        assert res.suggest_queued
        n = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'suggest_people'"
                                     " AND dedupe_key = :k"), {"k": f"asset:{video}"})).scalar_one()
        assert n == 1


async def test_clusters_never_take_video_faces(engine):
    """Video faces are never grouped: store_clusters leaves them out (the database would abort otherwise)."""
    async with engine.begin() as conn:
        model = await face_model(conn)
        s = new_seed()
        video = await make_asset(conn, video=True)
        v1 = await make_face(conn, video, model, rand_vec(s), video_ms=1000)
        v2 = await make_face(conn, video, model, rand_vec(s + 1), video_ms=11000, box=(0.5, 0.5, 0.2, 0.2))
        p1, p2, p3 = [await make_asset(conn) for _ in range(3)]
        f1 = await make_face(conn, p1, model, rand_vec(s + 2))
        f2 = await make_face(conn, p2, model, rand_vec(s + 3))
        f3 = await make_face(conn, p3, model, rand_vec(s + 4))
        kept = await store_clusters(conn, model, [[f1, f2, v1], [f3, v2]])
        # group one keeps its two photo faces; group two shrinks to one photo face and is dropped
        assert kept == 1
        rows = dict((await conn.execute(text(
            "SELECT id, cluster_id IS NOT NULL FROM faces WHERE id = ANY(:i)"), {"i": [v1, v2, f1, f2, f3]})).all())
        assert rows == {v1: False, v2: False, f1: True, f2: True, f3: False}
