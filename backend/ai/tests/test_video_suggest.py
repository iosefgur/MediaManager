"""Suggestions for faces in videos, and the scenarios of "Faces in videos" at database level.

Synthetic vectors only. Counts are of the test's own videos and photos (the database is shared)."""

import pytest
from sqlalchemy import text

from backend.ai.store import store_clusters
from backend.ai.suggest import (
    DEFAULT_VIDEO_MATCH_MIN,
    suggest_for_asset,
    suggest_for_person,
    video_match_min,
)
from backend.ai.tests.helpers import (
    face_model,
    face_row,
    make_asset,
    make_face,
    make_person,
    make_user,
    near,
    new_seed,
    rand_vec,
)


async def world(conn):
    model = await face_model(conn)
    user = await make_user(conn)
    person = await make_person(conn, user)
    return model, user, person


def test_video_threshold(monkeypatch):
    monkeypatch.delenv("MM_VIDEO_FACE_MATCH_MIN", raising=False)
    assert video_match_min() == DEFAULT_VIDEO_MATCH_MIN == 0.55
    monkeypatch.setenv("MM_VIDEO_FACE_MATCH_MIN", "0.7")
    assert video_match_min() == 0.7
    monkeypatch.setenv("MM_VIDEO_FACE_MATCH_MIN", "x")
    assert video_match_min() == 0.55


async def test_video_face_uses_the_stricter_cutoff(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        photo = await make_asset(conn)
        await make_face(conn, photo, model, base, person_id=person, status="confirmed", user_id=user)
        video = await make_asset(conn, video=True)
        weak = await make_face(conn, video, model, near(base, 0.52, new_seed()), video_ms=1000)
        strong = await make_face(conn, video, model, near(base, 0.7, new_seed()), video_ms=11000,
                                 box=(0.5, 0.5, 0.2, 0.2), track=1)
        out = await suggest_for_asset(conn, video)
        assert (await face_row(conn, weak))["person_status"] == "none"  # 0.52 passes for photos, not videos
        r = await face_row(conn, strong)
        assert (r["person_id"], r["person_status"]) == (person, "suggested")
        assert out.persons == {person} and out.assets == {video}
        # the same similarity on a photo is suggested at 0.50
        other = await make_asset(conn)
        w = await make_face(conn, other, model, near(base, 0.52, new_seed()))
        await suggest_for_asset(conn, other)
        assert (await face_row(conn, w))["person_status"] == "suggested"


async def test_confirmed_video_face_is_a_reference_for_videos_not_for_photos(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        v1 = await make_asset(conn, video=True)
        await make_face(conn, v1, model, base, video_ms=1000, person_id=person, status="confirmed", user_id=user)
        v2 = await make_asset(conn, video=True)
        f_video = await make_face(conn, v2, model, near(base, 0.8, new_seed()), video_ms=5000)
        photo = await make_asset(conn)
        f_photo = await make_face(conn, photo, model, near(base, 0.8, new_seed()))
        await suggest_for_asset(conn, v2)
        await suggest_for_asset(conn, photo)
        assert (await face_row(conn, f_video))["person_id"] == person
        assert (await face_row(conn, f_photo))["person_status"] == "none"  # decision 18: photos unchanged


async def test_by_person_video_and_photo_candidates(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        photo0 = await make_asset(conn)
        await make_face(conn, photo0, model, base, person_id=person, status="confirmed", user_id=user)
        video0 = await make_asset(conn, video=True)
        vbase = near(base, 0.9, new_seed())
        await make_face(conn, video0, model, vbase, video_ms=1000, person_id=person, status="confirmed", user_id=user)
        photo = await make_asset(conn)
        photo_face = await make_face(conn, photo, model, near(base, 0.6, new_seed()))
        video = await make_asset(conn, video=True)
        weak_video = await make_face(conn, video, model, near(base, 0.52, new_seed()), video_ms=2000)
        a = await make_face(conn, video, model, near(base, 0.8, new_seed()), video_ms=12000, box=(0.5, 0.5, 0.2, 0.2), track=1)
        b = await make_face(conn, video, model, near(vbase, 0.8, new_seed()), video_ms=22000, box=(0.1, 0.5, 0.2, 0.2), track=2)
        out = await suggest_for_person(conn, person)
        assert (await face_row(conn, photo_face))["person_id"] == person
        assert (await face_row(conn, weak_video))["person_status"] == "none"
        # one person on several faces of one video: allowed
        assert (await face_row(conn, a))["person_id"] == person
        assert (await face_row(conn, b))["person_id"] == person
        assert out.assets >= {photo, video}


async def test_removed_person_is_never_suggested_on_the_video(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        photo = await make_asset(conn)
        await make_face(conn, photo, model, base, person_id=person, status="confirmed", user_id=user)
        video = await make_asset(conn, video=True)
        await conn.execute(text(
            "INSERT INTO video_people (asset_id, person_id, source, status, decided_by, decided_at)"
            " VALUES (:a, :p, 'human', 'removed', :u, now())"), {"a": video, "p": person, "u": user})
        f = await make_face(conn, video, model, near(base, 0.9, new_seed()), video_ms=1000)
        await suggest_for_asset(conn, video)
        assert (await face_row(conn, f))["person_status"] == "none"
        await suggest_for_person(conn, person)  # the database would abort if it tried
        assert (await face_row(conn, f))["person_status"] == "none"


async def test_rejection_bars_a_person_on_a_video_face(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        photo = await make_asset(conn)
        await make_face(conn, photo, model, base, person_id=person, status="confirmed", user_id=user)
        video = await make_asset(conn, video=True)
        f = await make_face(conn, video, model, near(base, 0.9, new_seed()), video_ms=1000)
        await conn.execute(text("INSERT INTO face_rejections (face_id, person_id, decided_by) VALUES (:f, :p, :u)"),
                           {"f": f, "p": person, "u": user})
        await suggest_for_asset(conn, video)
        await suggest_for_person(conn, person)
        assert (await face_row(conn, f))["person_status"] == "none"


async def test_person_confirmed_on_the_video_may_be_suggested_on_another_face(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        base = rand_vec(new_seed())
        video = await make_asset(conn, video=True)
        await make_face(conn, video, model, base, video_ms=1000, person_id=person, status="confirmed", user_id=user)
        f = await make_face(conn, video, model, near(base, 0.8, new_seed()), video_ms=21000,
                            box=(0.5, 0.5, 0.2, 0.2), track=1)
        await suggest_for_asset(conn, video)
        assert (await face_row(conn, f))["person_id"] == person
        g = await make_face(conn, video, model, near(base, 0.8, new_seed()), video_ms=31000,
                            box=(0.1, 0.6, 0.2, 0.2), track=2)
        await suggest_for_person(conn, person)
        assert (await face_row(conn, g))["person_id"] == person
        assert (await face_row(conn, f))["person_id"] == person  # not cleared by the confirmation on the video


# ------------------------------------------------------------------ scenarios (exact counts, own data)


async def test_scenario_person_found_only_in_a_video(engine):
    """A person with no photo face: their confirmed face in a video puts them in exactly that video."""
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        v1, v2, v3 = [await make_asset(conn, video=True) for _ in range(3)]
        vec = rand_vec(new_seed())
        await make_face(conn, v1, model, vec, video_ms=3000, person_id=person, status="confirmed", user_id=user)
        await make_face(conn, v2, model, near(vec, 0.9, new_seed()), video_ms=4000)
        await make_face(conn, v3, model, rand_vec(new_seed()), video_ms=5000)
        await suggest_for_asset(conn, v2)
        await suggest_for_asset(conn, v3)
        rows = (await conn.execute(text(
            "SELECT asset_id, status, source FROM video_people WHERE person_id = :p ORDER BY asset_id"),
            {"p": person})).all()
        assert rows == [(v1, "confirmed", "video_face")]  # exactly one video, the confirmed one
        suggested = (await conn.execute(text(
            "SELECT DISTINCT asset_id FROM faces WHERE person_id = :p AND person_status = 'suggested'"),
            {"p": person})).scalars().all()
        assert suggested == [v2]  # the near face is a suggestion (not yet in the person's videos)
        photo_assets = (await conn.execute(text(
            "SELECT count(DISTINCT asset_id) FROM faces WHERE person_id = :p AND person_status = 'confirmed'"
            " AND video_ms IS NULL"), {"p": person})).scalar_one()
        assert photo_assets == 0


async def test_scenario_confirmed_video_face_replaces_a_guess(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        video = await make_asset(conn, video=True)
        await conn.execute(text(
            "INSERT INTO video_people (asset_id, person_id, source, status, photo_count)"
            " VALUES (:a, :p, 'same_folder_photos', 'probable', 2)"), {"a": video, "p": person})
        face = await make_face(conn, video, model, rand_vec(new_seed()), video_ms=1000)
        count = "SELECT status, source FROM video_people WHERE asset_id = :a AND person_id = :p"
        assert (await conn.execute(text(count), {"a": video, "p": person})).all() == [("probable", "same_folder_photos")]
        await conn.execute(text(
            "UPDATE faces SET person_id = :p, person_status = 'confirmed', decided_by = :u, decided_at = now()"
            " WHERE id = :f"), {"p": person, "u": user, "f": face})
        assert (await conn.execute(text(count), {"a": video, "p": person})).all() == [("confirmed", "video_face")]
        n = (await conn.execute(text(
            "SELECT count(*) FILTER (WHERE status = 'probable'), count(*) FILTER (WHERE status = 'confirmed')"
            " FROM video_people WHERE person_id = :p"), {"p": person})).one()
        assert tuple(n) == (0, 1)  # the guess is gone, one confirmed video


async def test_scenario_video_faces_never_counted_as_photos(engine):
    async with engine.begin() as conn:
        model, user, person = await world(conn)
        photo = await make_asset(conn)
        await make_face(conn, photo, model, rand_vec(new_seed()), person_id=person, status="confirmed", user_id=user)
        for _ in range(3):
            video = await make_asset(conn, video=True)
            await make_face(conn, video, model, rand_vec(new_seed()), video_ms=1000, person_id=person,
                            status="confirmed", user_id=user)
        counts = (await conn.execute(text(
            "SELECT count(DISTINCT f.asset_id) FILTER (WHERE a.asset_type = 'image'),"
            " count(DISTINCT f.asset_id) FILTER (WHERE a.asset_type = 'video'), count(*)"
            " FROM faces f JOIN assets a ON a.id = f.asset_id"
            " WHERE f.person_id = :p AND f.person_status = 'confirmed'"), {"p": person})).one()
        assert tuple(counts) == (1, 3, 4)
        by_time = (await conn.execute(text(
            "SELECT count(DISTINCT asset_id) FROM faces WHERE person_id = :p AND person_status = 'confirmed'"
            " AND video_ms IS NULL"), {"p": person})).scalar_one()
        assert by_time == 1  # the photo count rule: video_ms IS NULL


async def test_scenario_video_faces_never_in_groups(engine):
    async with engine.begin() as conn:
        model = await face_model(conn)
        s = new_seed()
        video = await make_asset(conn, video=True)
        vids = [await make_face(conn, video, model, rand_vec(s + i), video_ms=1000 * (i + 1),
                                box=(0.1 * i, 0.1, 0.1, 0.1), track=i) for i in range(3)]
        photos = [await make_asset(conn) for _ in range(2)]
        pf = [await make_face(conn, a, model, rand_vec(s + 10 + i)) for i, a in enumerate(photos)]
        kept = await store_clusters(conn, model, [[*vids, *pf]])
        assert kept == 1
        grouped = (await conn.execute(text(
            "SELECT array_agg(id ORDER BY id) FROM faces WHERE id = ANY(:i) AND cluster_id IS NOT NULL"),
            {"i": [*vids, *pf]})).scalar_one()
        assert grouped == sorted(pf)
        with pytest.raises(Exception, match="faces_video_ungrouped_check"):
            async with conn.begin_nested():
                await conn.execute(text("UPDATE faces SET cluster_id = (SELECT cluster_id FROM faces WHERE id = :p)"
                                        " WHERE id = :v"), {"p": pf[0], "v": vids[0]})
