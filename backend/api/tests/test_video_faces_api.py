"""Faces in videos, server side (docs/architecture.md, "Faces in videos"; docs/openapi.yaml). Synthetic
data only: invented videos, frames of solid colour, unit vectors."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import text

from backend.api import people as people_mod
from backend.api.tests.aihelp import (
    FACE_MODEL,
    install_fake_store,
    lit,
    make_asset,
    make_face,
    make_folder,
    make_model,
    make_person,
    unit,
    wipe,
)
from backend.api.tests.test_workers import MODELS, claim, ref, register
from backend.api.tests.video_world import video_asset
from backend.core import videofaces
from backend.core.jobs import enqueue
from backend.core.playback import playback_path
from backend.core.tests.test_video import _real_tools
from backend.core.video import tool_path

pytestmark = pytest.mark.usefixtures("clean")
FRAMES = [{"ms": 1000, "width": 160, "height": 120}, {"ms": 9000, "width": 160, "height": 120},
          {"ms": 18000, "width": 160, "height": 120}]


@pytest.fixture
async def clean(engine):
    async def wipe_all():
        await wipe(engine)  # faces first: video_people rows of confirmed faces cannot be deleted
        async with engine.begin() as conn:
            await conn.execute(text("SET LOCAL session_replication_role = replica"))
            await conn.execute(text("DELETE FROM video_people"))

    await wipe_all()
    yield
    await wipe_all()


async def make_video(engine, name="v.mp4", **kw):
    fid = await make_folder(engine, "VideoFaces")
    async with engine.begin() as conn:
        return await video_asset(conn, fid, f"{os.urandom(3).hex()}-{name}", **kw)


async def video_face(engine, aid, model, ms=1000, track=0, vec=None, person=None, status="none", user=None,
                     match=None, box=(0.2, 0.2, 0.3, 0.3), score=0.9):
    async with engine.begin() as conn:
        return (await conn.execute(text(
            "INSERT INTO faces (asset_id, model_id, x, y, w, h, detection_score, embedding, video_ms, video_track,"
            " person_id, person_status, match_score, decided_by, decided_at)"
            " VALUES (:a, :m, :x, :y, :w, :h, :s, CAST(:e AS vector), :ms, :t, :p, :st, :mt, :u,"
            " CASE WHEN CAST(:u AS bigint) IS NULL THEN NULL ELSE now() END) RETURNING id"),
            {"a": aid, "m": model, "x": box[0], "y": box[1], "w": box[2], "h": box[3], "s": score,
             "e": lit(vec or unit(512, (0, 1.0))), "ms": ms, "t": track, "p": person, "st": status, "mt": match,
             "u": user})).scalar_one()


def write_frames(settings, aid, frames=FRAMES):
    folder = videofaces.frames_dir(settings.data_dir, aid)
    folder.mkdir(parents=True, exist_ok=True)
    for f in frames:
        Image.new("RGB", (f["width"], f["height"]), (90, 120, 150)).save(folder / f"{f['ms']}.jpg")
    return folder


async def detect_job(engine, aid, frames=FRAMES):
    async with engine.begin() as conn:
        return await enqueue(conn, "detect_video_faces", f"asset:{aid}", aid, {"frames": frames})


async def leased(client, users, engine, settings, frames=FRAMES, write=True):
    """A video with a leased detect_video_faces job: (asset id, job id, token, worker headers, model id)."""
    model = await make_model(engine, "face", FACE_MODEL)
    aid, _ = await make_video(engine)
    if write:
        write_frames(settings, aid, frames)
    await detect_job(engine, aid, frames)
    _, h = await register(client, users)
    r = await claim(client, h, ["detect_video_faces"])
    assert r.status_code == 200, r.text
    return aid, r.json()["jobs"], h, model


def result(faces, method="tracks-1", read=3):
    return {"job_type": "detect_video_faces", "model": ref(FACE_MODEL), "method": method, "frames_read": read,
            "faces": faces}


def vface(frame=0, track=0, box=(0.1, 0.1, 0.2, 0.2), k=0):
    return {"frame": frame, "track": track, "box": {"x": box[0], "y": box[1], "w": box[2], "h": box[3]},
            "detection_score": 0.9, "embedding": unit(512, (k, 1.0))}


# ---------------------------------------------------------------- the worker protocol

async def test_claim_gives_frames_and_duration_and_needs_the_face_model(client, users, engine, settings):
    aid, jobs, h, _ = await leased(client, users, engine, settings)
    assert len(jobs) == 1
    assert jobs[0]["input"] == {
        "job_type": "detect_video_faces", "asset_id": aid, "duration_ms": 42000,
        "frames": [{"index": i, **f} for i, f in enumerate(FRAMES)]}
    no_model = await claim(client, h, ["detect_video_faces"], models={})
    assert (no_model.status_code, no_model.json()["code"]) == (422, "validation_failed")
    assert (await claim(client, h, ["detect_video_faces", "detect_faces", "embed_image", "cluster_faces"], models=MODELS)).status_code == 200


async def test_frames_gone_fail_the_job_without_retry_and_queue_sampling_again(client, users, engine, settings):
    aid, jobs, h, _ = await leased(client, users, engine, settings, write=False)
    assert jobs == []
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT job_type, status, error_code, attempts FROM jobs WHERE asset_id = :a ORDER BY id"),
                                   {"a": aid})).all()
    assert [tuple(r) for r in rows] == [("detect_video_faces", "failed", "frames_missing", 1), ("sample_video_frames", "queued", None, 0)]


async def test_get_frame_rules(client, users, engine, settings):
    aid, jobs, h, _ = await leased(client, users, engine, settings)
    jid = jobs[0]["id"]
    ok = await client.get(f"/worker/jobs/{jid}/frames/1", headers=h)
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg" and ok.headers["cache-control"] == "no-store"
    assert Image.open(__import__("io").BytesIO(ok.content)).size == (160, 120)
    assert (await client.get(f"/worker/jobs/{jid}/frames/3", headers=h)).json()["code"] == "not_found"
    assert (await client.get(f"/worker/jobs/{jid}/frames/400", headers=h)).status_code == 422
    assert (await client.get(f"/worker/jobs/{jid}/frames/0", headers=users["ann"][1])).status_code == 401
    _, other = await register(client, users, "other")
    assert (await client.get(f"/worker/jobs/{jid}/frames/0", headers=other)).status_code == 403
    assert (await client.get("/worker/jobs/999999/frames/0", headers=h)).status_code == 403
    (videofaces.frames_dir(settings.data_dir, aid) / "9000.jpg").unlink()
    gone = await client.get(f"/worker/jobs/{jid}/frames/1", headers=h)
    assert (gone.status_code, gone.json()["code"]) == (404, "not_found")


async def test_complete_stores_through_the_store_cuts_crops_and_cleans_up(client, users, engine, settings, monkeypatch):
    fake = install_fake_store(monkeypatch)
    aid, jobs, h, _ = await leased(client, users, engine, settings)
    jid, token = jobs[0]["id"], jobs[0]["lease_token"]
    async with engine.connect() as conn:
        digest = bytes((await conn.execute(text("SELECT content_hash FROM assets WHERE id = :a"), {"a": aid})).scalar_one())
    old = videofaces.crop_path(settings.data_dir, digest, 555)
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"old")
    fake.deleted_face_ids = [555]
    r = await client.post(f"/worker/jobs/{jid}/complete", headers=h, json={
        "lease_token": token, "result": result([vface(0, 0), vface(2, 0, k=1), vface(1, 1, k=2)])})
    assert r.status_code == 204, r.text
    assert fake.calls == [("video_faces", aid, fake.calls[0][2], 3, 3, "tracks-1", 3)]
    for n in range(3):
        assert videofaces.crop_path(settings.data_dir, digest, 9000 + n).read_bytes()[:4] == b"RIFF"
    assert not old.exists() and not videofaces.frames_dir(settings.data_dir, aid).exists()
    async with engine.connect() as conn:
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :j"), {"j": jid})).scalar_one() == "done"


@pytest.mark.parametrize("faces, why", [
    ([vface(3)], "frame not in the input"),
    ([vface(0, 0), vface(1, 0), vface(2, 0), vface(2, 0)], "four in a track"),
    ([vface(0, 0, k=1), vface(0, 0, k=2)], "two of one frame in a track"),
    ([vface(0, 0), vface(1, 0)], "less than a second apart"),
])
async def test_complete_validation(client, users, engine, settings, monkeypatch, faces, why):
    fake = install_fake_store(monkeypatch)
    frames = FRAMES if why != "less than a second apart" else [FRAMES[0], {"ms": 1900, "width": 160, "height": 120}]
    aid, jobs, h, _ = await leased(client, users, engine, settings, frames=frames)
    r = await client.post(f"/worker/jobs/{jobs[0]['id']}/complete", headers=h,
                          json={"lease_token": jobs[0]["lease_token"], "result": result(faces)})
    assert (r.status_code, r.json()["code"]) == (422, "validation_failed"), why
    assert fake.calls == [] and videofaces.frames_dir(settings.data_dir, aid).exists()


async def test_complete_wrong_type_store_refusal_and_model(client, users, engine, settings, monkeypatch):
    fake = install_fake_store(monkeypatch)
    aid, jobs, h, _ = await leased(client, users, engine, settings)
    jid, token = jobs[0]["id"], jobs[0]["lease_token"]
    wrong = {"job_type": "detect_faces", "model": ref(FACE_MODEL), "faces": []}
    assert (await client.post(f"/worker/jobs/{jid}/complete", headers=h, json={"lease_token": token, "result": wrong})).status_code == 422
    fake.fail = True
    r = await client.post(f"/worker/jobs/{jid}/complete", headers=h, json={"lease_token": token, "result": result([vface()])})
    assert (r.status_code, r.json()["code"]) == (422, "validation_failed")
    fake.fail = False
    bad_model = result([]) | {"model": {"provider": "local", "name": "other", "version": "1"}}
    r = await client.post(f"/worker/jobs/{jid}/complete", headers=h, json={"lease_token": token, "result": bad_model})
    assert (r.status_code, r.json()["code"]) == (409, "model_mismatch")
    async with engine.connect() as conn:  # nothing was finished by the refusals
        assert (await conn.execute(text("SELECT status FROM jobs WHERE id = :j"), {"j": jid})).scalar_one() == "running"
    assert videofaces.frames_dir(settings.data_dir, aid).exists()
    ok = await client.post(f"/worker/jobs/{jid}/complete", headers=h, json={"lease_token": token, "result": result([])})
    assert ok.status_code == 204


async def test_a_300_face_result_fits_the_body_limit(client, users, engine, settings, monkeypatch):
    install_fake_store(monkeypatch)
    frames = [{"ms": 1000 * (i + 1), "width": 160, "height": 120} for i in range(300)]
    aid, jobs, h, _ = await leased(client, users, engine, settings, frames=frames)
    faces = [vface(i, i, k=i % 500) for i in range(300)]
    r = await client.post(f"/worker/jobs/{jobs[0]['id']}/complete", headers=h,
                          json={"lease_token": jobs[0]["lease_token"], "result": result(faces, read=300)})
    assert r.status_code == 204, r.text[:200]


async def test_failing_for_good_deletes_the_frames_but_a_retry_keeps_them(client, users, engine, settings):
    aid, jobs, h, _ = await leased(client, users, engine, settings)
    jid, token = jobs[0]["id"], jobs[0]["lease_token"]
    assert (await client.post(f"/worker/jobs/{jid}/fail", headers=h, json={"lease_token": token, "action": "retry"})).status_code == 204
    assert videofaces.frames_dir(settings.data_dir, aid).exists()
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET run_after = now() WHERE id = :j"), {"j": jid})
    jobs = (await claim(client, h, ["detect_video_faces"])).json()["jobs"]
    r = await client.post(f"/worker/jobs/{jobs[0]['id']}/fail", headers=h,
                          json={"lease_token": jobs[0]["lease_token"], "action": "give_up", "code": "bad"})
    assert r.status_code == 204 and not videofaces.frames_dir(settings.data_dir, aid).exists()


async def test_embeddings_and_face_count_never_include_video_faces(client, users, engine):
    model = await make_model(engine, "face", FACE_MODEL)
    photo = await make_asset(engine, "p.jpg")
    pf = await make_face(engine, photo, model, unit(512, (1, 1.0)))
    aid, _ = await make_video(engine)
    vf = await video_face(engine, aid, model)
    _, h = await register(client, users)
    async with engine.begin() as conn:
        await enqueue(conn, "cluster_faces", "library")
    jobs = (await claim(client, h, ["cluster_faces"])).json()["jobs"]
    assert jobs[0]["input"]["face_count"] == 1
    r = await client.get("/worker/face-embeddings", headers=h)
    assert r.status_code == 200 and len(r.content) == 2056
    assert int.from_bytes(r.content[:8], "little") == pf and pf != vf


# ---------------------------------------------------------------- faces for clients

async def test_faces_listing_detail_and_ungrouped(client, users, engine):
    ann = users["ann"][1]
    model = await make_model(engine, "face", FACE_MODEL)
    photo = await make_asset(engine, "pf.jpg")
    pf = await make_face(engine, photo, model, unit(512, (1, 1.0)))
    aid, _ = await make_video(engine)
    late = await video_face(engine, aid, model, ms=9000, track=1)
    early = await video_face(engine, aid, model, ms=1000, track=0)
    again = await video_face(engine, aid, model, ms=1000, track=2)
    detail = (await client.get(f"/assets/{aid}", headers=ann)).json()
    assert [f["id"] for f in detail["faces"]] == [early, again, late]
    assert [(f["video_ms"], f["video_track"]) for f in detail["faces"]] == [(1000, 0), (1000, 2), (9000, 1)]
    photo_detail = (await client.get(f"/assets/{photo}", headers=ann)).json()
    assert (photo_detail["faces"][0]["video_ms"], photo_detail["faces"][0]["video_track"]) == (None, None)
    listed = (await client.get("/faces", headers=ann, params={"asset_id": aid})).json()["items"]
    assert sorted(f["id"] for f in listed) == sorted([early, again, late]) and all(f["cluster_id"] is None for f in listed)
    ungrouped = (await client.get("/faces", headers=ann, params={"status": "none", "ungrouped": "true"})).json()["items"]
    assert [f["id"] for f in ungrouped] == [pf]  # photo faces only
    plain = (await client.get("/faces", headers=ann, params={"status": "none"})).json()["items"]
    assert sorted(f["id"] for f in plain) == sorted([pf, early, again, late])


async def test_hidden_video_faces_are_not_listed(client, users, engine):
    model = await make_model(engine, "face", FACE_MODEL)
    aid, _ = await make_video(engine, name="gone.mp4", status="missing")
    await video_face(engine, aid, model)
    r = await client.get("/faces", headers=users["ann"][1], params={"status": "none"})
    assert r.json()["items"] == []


def _clip(path: Path):
    from backend.core.config import Settings

    s = Settings(database_url="postgresql://x", data_dir=Path("."))
    subprocess.run([tool_path(s, "ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=gray:size=320x240:rate=10:d=6", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],  # noqa: S603
                   check=True, timeout=60)


async def test_face_image_stored_recut_and_not_ready(client, users, engine, settings):
    ann = users["ann"][1]
    model = await make_model(engine, "face", FACE_MODEL)
    aid, h = await make_video(engine)
    fid = await video_face(engine, aid, model, ms=2000, box=(0.4, 0.4, 0.2, 0.2))
    nope = await client.get(f"/faces/{fid}/image", headers=ann)
    assert (nope.status_code, nope.json()["code"]) == (404, "preview_not_ready")
    stored = videofaces.crop_path(settings.data_dir, h, fid)
    stored.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (40, 40), (1, 2, 3)).save(stored, "WEBP")
    r = await client.get(f"/faces/{fid}/image", headers=ann)
    assert r.status_code == 200 and r.content == stored.read_bytes() and r.headers["content-type"] == "image/webp"
    assert (await client.get(f"/faces/{fid}/image", headers={**ann, "If-None-Match": r.headers["etag"]})).status_code == 304
    if not _real_tools():
        return
    stored.unlink()
    copy = playback_path(settings.data_dir, h)
    copy.parent.mkdir(parents=True, exist_ok=True)
    _clip(copy)
    again = await client.get(f"/faces/{fid}/image", headers=ann)
    assert again.status_code == 200 and Image.open(__import__("io").BytesIO(again.content)).size[0] <= 256
    assert stored.is_file()  # kept for the next time
    shutil.rmtree(copy.parent, ignore_errors=True)


# ---------------------------------------------------------------- decisions and people of the video

class Events:
    def __init__(self, monkeypatch):
        self.sent = []

        async def spy(conn, ids, aspects):
            self.sent.append((sorted(ids), list(aspects)))

        monkeypatch.setattr(people_mod, "publish_asset_changes", spy)


async def test_confirming_a_video_face_confirms_the_person_in_the_video_and_clearing_takes_it_back(
        client, users, engine, monkeypatch):
    ann = users["ann"][1]
    ev = Events(monkeypatch)
    model = await make_model(engine, "face", FACE_MODEL)
    person = await make_person(engine, "Vera Quill", users["ann"][0])
    aid, _ = await make_video(engine)
    fid = await video_face(engine, aid, model, status="suggested", person=person, match=0.7)
    async with engine.begin() as conn:  # a guess from nearby photos
        await conn.execute(text("INSERT INTO video_people (asset_id, person_id, source, status, photo_count)"
                                " VALUES (:a, :p, 'same_folder_photos', 'probable', 1)"), {"a": aid, "p": person})
    face = (await client.get("/faces", headers=ann, params={"asset_id": aid})).json()["items"][0]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
        {"face_id": fid, "revision": face["revision"], "action": "confirm", "person_id": person}]})
    assert r.json()["results"][0]["result"] == "applied"
    assert ([aid], ["faces", "people"]) in ev.sent
    d = (await client.get(f"/assets/{aid}", headers=ann)).json()
    assert [(v["person_id"], v["status"], v["source"]) for v in d["video_people"]] == [(person, "confirmed", "video_face")]
    p = (await client.get(f"/people/{person}", headers=ann)).json()
    assert (p["photo_count"], p["video_count"], p["probable_video_count"], p["confirmed_count"]) == (0, 1, 0, 1)
    assert p["cover_face_id"] == fid  # no photo face: the video face
    removal = await client.post("/assets/bulk-video-people", headers=ann,
                                json={"asset_ids": [aid], "person_ids": [person], "action": "remove"})
    assert (removal.json()["matched"], removal.json()["changed"], removal.json()["skipped"]) == (1, 0, 1)
    face = (await client.get("/faces", headers=ann, params={"asset_id": aid})).json()["items"][0]
    r = await client.post("/faces/decisions", headers=ann, json={"decisions": [
        {"face_id": fid, "revision": face["revision"], "action": "clear"}]})
    assert r.json()["results"][0]["result"] == "applied"
    d = (await client.get(f"/assets/{aid}", headers=ann)).json()
    assert d["video_people"] == []  # the confirmation it made is gone; borrow_from_photos is queued
    async with engine.connect() as conn:
        queued = (await conn.execute(text("SELECT count(*) FROM jobs WHERE job_type = 'borrow_from_photos'"
                                          " AND dedupe_key = :k"), {"k": f"asset:{aid}"})).scalar_one()
    assert queued == 1
    assert ([aid], ["faces", "people"]) in ev.sent[1:]


async def test_removing_a_person_takes_back_suggestions_and_says_faces(client, users, engine, monkeypatch):
    ann = users["ann"][1]
    ev = Events(monkeypatch)
    model = await make_model(engine, "face", FACE_MODEL)
    person = await make_person(engine, "Wren Ash", users["ann"][0])
    aid, _ = await make_video(engine)
    other, _ = await make_video(engine, name="o.mp4")
    fid = await video_face(engine, aid, model, status="suggested", person=person, match=0.7)
    r = await client.post("/assets/bulk-video-people", headers=ann,
                          json={"asset_ids": [aid, other], "person_ids": [person], "action": "remove"})
    assert (r.json()["changed"], r.json()["skipped"]) == (2, 0)
    assert ([aid], ["people", "faces"]) in ev.sent and ([other], ["people"]) in ev.sent
    face = (await client.get("/faces", headers=ann, params={"asset_id": aid})).json()["items"][0]
    assert (face["id"], face["person_status"], face["person_id"]) == (fid, "none", None)


async def test_photo_count_never_counts_video_faces_and_the_cover_prefers_photo_faces(client, users, engine):
    ann = users["ann"][1]
    model = await make_model(engine, "face", FACE_MODEL)
    person = await make_person(engine, "Ivo Marsh", users["ann"][0])
    photo = await make_asset(engine, "ph.jpg")
    pf = await make_face(engine, photo, model, unit(512, (1, 1.0)), score=0.5, person=person, status="confirmed", user_id=users["ann"][0])
    aid, _ = await make_video(engine)
    await video_face(engine, aid, model, score=0.99, person=person, status="confirmed", user=users["ann"][0])
    p = (await client.get(f"/people/{person}", headers=ann)).json()
    assert (p["photo_count"], p["video_count"], p["confirmed_count"], p["cover_face_id"]) == (1, 1, 2, pf)
    listed = {x["id"]: x for x in (await client.get("/people", headers=ann)).json()["items"]}
    assert listed[person] == p
    q = await client.post("/assets/query", headers=ann, json={"filter": {"person_ids": [person], "media_kind": "image"}, "limit": 50})
    assert [i["id"] for i in q.json()["items"]] == [photo]


# ---------------------------------------------------------------- jobs

async def test_reprocess_queues_sampling_for_ready_visible_videos_only(client, users, engine):
    ready, _ = await make_video(engine, name="r.mp4")
    nocopy, _ = await make_video(engine, name="n.mp4")
    hidden, _ = await make_video(engine, name="h.mp4", status="missing")
    busy, _ = await make_video(engine, name="b.mp4")
    photo = await make_asset(engine, "x.jpg")
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET playback_at = now() WHERE id = ANY(CAST(:a AS bigint[]))"), {"a": [ready, hidden, busy]})
        await enqueue(conn, "sample_video_frames", f"asset:{busy}", busy)
    ids = [ready, nocopy, hidden, busy, photo]
    body = {"job_type": "detect_video_faces", "selection": {"asset_ids": ids}}
    assert (await client.post("/jobs/reprocess", headers=users["ann"][1], json=body)).status_code == 403
    r = await client.post("/jobs/reprocess", headers=users["root"][1], json=body)
    assert r.status_code == 202 and r.json() == {"matched": 5, "changed": 1, "skipped": 4}
    async with engine.connect() as conn:
        queued = (await conn.execute(text("SELECT asset_id FROM jobs WHERE job_type = 'sample_video_frames'"
                                          " AND status = 'queued' AND asset_id = ANY(CAST(:a AS bigint[])) ORDER BY asset_id"),
                                     {"a": ids})).scalars().all()
    assert queued == sorted([ready, busy])
    again = await client.post("/jobs/reprocess", headers=users["root"][1], json=body)
    assert again.json()["changed"] == 0


async def test_failed_detect_job_is_left_out_once_the_faces_were_looked_for(client, users, engine):
    aid, _ = await make_video(engine)
    job = await detect_job(engine, aid)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE jobs SET status = 'failed', error_code = 'x', finished_at = now() - interval '1 hour' WHERE id = :j"), {"j": job})

    async def failed():
        rows = (await client.get("/jobs/summary", headers=users["ann"][1])).json()["items"]
        listed = (await client.get("/jobs", headers=users["root"][1], params={"status": "failed", "job_type": "detect_video_faces"})).json()["items"]
        return next(r["failed"] for r in rows if r["job_type"] == "detect_video_faces"), len(listed)

    assert await failed() == (1, 1)
    async with engine.begin() as conn:
        await conn.execute(text("UPDATE assets SET video_faces_at = now() WHERE id = :a"), {"a": aid})
    assert await failed() == (0, 0)
