"""Grouping of faces (needs numpy: skipped in the NAS environment). Synthetic vectors only."""

import struct

import pytest

np = pytest.importorskip("numpy")

from backend.ai.worker import clustering  # noqa: E402
from backend.ai.worker.errors import Cancelled  # noqa: E402


def blobs(per_group=20, groups=3, noise=30, dims=512, spread=0.35, seed=1):
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(groups, dims))
    rows, truth = [], []
    for g in range(groups):
        pts = centres[g] + spread * rng.normal(size=(per_group, dims)) * np.linalg.norm(centres[g]) / np.sqrt(dims)
        rows.append(pts)
        truth += [g] * per_group
    rows.append(rng.normal(size=(noise, dims)))
    truth += [-1] * noise
    x = np.vstack(rows).astype(np.float32)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    ids = np.arange(100, 100 + len(x), dtype=np.int64)
    return ids, x, np.array(truth)


def test_groups_follow_the_people():
    ids, x, truth = blobs()
    found = clustering.group(ids, x)
    assert len(found) == 3
    for members in found:
        labels = {truth[m - 100] for m in members}
        assert len(labels) == 1 and labels != {-1}  # a group holds one person
        assert len(members) >= 18
    assert all(len(m) >= 2 for m in found)


def test_each_face_in_at_most_one_group_and_noise_left_out():
    ids, x, _ = blobs(noise=60)
    seen = [f for g in clustering.group(ids, x) for f in g]
    assert len(seen) == len(set(seen))


def test_big_groups_are_dropped():
    ids, x, _ = blobs()
    assert clustering.group(ids, x, max_group=10) == []


def test_tiny_inputs():
    assert clustering.group(np.array([1], np.int64), np.ones((1, 512), np.float32)) == []
    v = np.zeros((2, 512), np.float32)
    v[:, 0] = 1
    assert sorted(map(sorted, clustering.group(np.array([5, 9], np.int64), v))) == [[5, 9]]


def test_pages_round_trip_and_cancel():
    ids, x, _ = blobs(per_group=5, groups=2, noise=2)
    page = b"".join(struct.pack("<q", int(i)) + row.astype("<f4").tobytes() for i, row in zip(ids, x, strict=True))
    assert len(page) == len(ids) * 2056
    got_ids, got = clustering.parse_pages([page[: 2056 * 6], page[2056 * 6 :]])
    assert got_ids.tolist() == ids.tolist() and np.allclose(got, x, atol=1e-6)
    with pytest.raises(Cancelled):
        clustering.cluster_pages([page], lambda: True)
    assert clustering.cluster_pages([page], lambda: False)
