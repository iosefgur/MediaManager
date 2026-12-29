"""Merging faces of a video into tracks (needs numpy; run with the worker's Python). Synthetic vectors."""

import pytest

np = pytest.importorskip("numpy")

from backend.ai.worker import tracks  # noqa: E402


def rand_vec(seed):
    v = np.random.default_rng(seed).normal(size=512)
    return (v / np.linalg.norm(v)).tolist()


def near(base, cos, seed):
    """A unit vector with cosine similarity `cos` to `base`."""
    b = np.asarray(base)
    o = np.asarray(rand_vec(seed))
    o = o - (o @ b) * b
    o /= np.linalg.norm(o)
    return (cos * b + np.sqrt(1 - cos * cos) * o).tolist()

BOX = {"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}


def cand(frame, ms, vec, score=0.9, px=100.0, sharp=100.0):
    return {"frame": frame, "ms": ms, "box": BOX, "detection_score": score, "embedding": vec,
            "px": px, "sharp": sharp}


def test_one_person_one_track_and_the_three_clearest():
    a = rand_vec(1)
    faces = [cand(i, 1000 + 10000 * i, near(a, 0.85, 100 + i), score=0.5 + 0.05 * i) for i in range(6)]
    out = tracks.build_tracks(faces)
    assert {f["track"] for f in out} == {0}
    assert [f["frame"] for f in out] == [3, 4, 5]  # the three highest scores, by time
    assert set(out[0]) == {"frame", "track", "box", "detection_score", "embedding"}


def test_two_people_numbered_by_first_appearance():
    a, b = rand_vec(1), rand_vec(2)
    faces = [cand(0, 1000, b), cand(1, 11000, a), cand(2, 21000, near(b, 0.9, 5)), cand(3, 31000, near(a, 0.9, 6))]
    out = tracks.build_tracks(faces)
    by_frame = {f["frame"]: f["track"] for f in out}
    assert by_frame == {0: 0, 2: 0, 1: 1, 3: 1}  # b appears first -> track 0


def test_two_faces_of_one_frame_never_share_a_track():
    a = rand_vec(1)
    faces = [cand(0, 1000, a), cand(0, 1000, near(a, 0.95, 7)), cand(1, 11000, near(a, 0.9, 8))]
    out = tracks.build_tracks(faces)
    frame0 = [f["track"] for f in out if f["frame"] == 0]
    assert len(frame0) == 2 and len(set(frame0)) == 2


def test_faces_at_least_one_second_apart_and_single_frame_track():
    a, b = rand_vec(1), rand_vec(2)
    faces = [cand(0, 1000, a), cand(1, 1400, near(a, 0.9, 3)), cand(2, 2100, near(a, 0.9, 4), score=0.6), cand(3, 5000, b)]
    out = tracks.build_tracks(faces)
    ours = [f for f in out if f["track"] == 0]
    times = sorted({0: 1000, 1: 1400, 2: 2100}[f["frame"]] for f in ours)
    assert all(y - x >= 1000 for x, y in zip(times, times[1:], strict=False))
    assert len([f for f in out if f["track"] == 1]) == 1


def test_unrelated_faces_stay_apart_and_empty_input():
    faces = [cand(i, 1000 * (i + 1), rand_vec(50 + i)) for i in range(5)]
    assert len({f["track"] for f in tracks.build_tracks(faces)}) == 5
    assert tracks.build_tracks([]) == []


def test_result_never_over_300_faces():
    faces = []
    for p in range(120):
        base = rand_vec(1000 + p)
        faces += [cand(p * 3 + k, 1000 + 40000 * p + 2000 * k, near(base, 0.9, 5000 + p * 3 + k)) for k in range(3)]
    out = tracks.build_tracks(faces)
    assert len(out) <= tracks.MAX_FACES
    assert max(f["track"] for f in out) < 120


def test_speed_of_merging_a_long_video():
    import time

    faces = []
    for p in range(8):
        base = rand_vec(2000 + p)
        faces += [cand(p * 100 + k, 1000 * (p * 100 + k), near(base, 0.8, 9000 + p * 100 + k)) for k in range(100)]
    start = time.perf_counter()
    tracks.build_tracks(faces)
    assert time.perf_counter() - start < 30  # 800 faces; measured in .work/video-faces/
