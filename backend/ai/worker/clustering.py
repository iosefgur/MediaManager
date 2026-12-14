"""Grouping of unnamed faces: nearest neighbours by cosine similarity, then Chinese whispers.

The method belongs to the worker and is not part of the model version: groups are replaced on every
run (docs/architecture.md, "AI worker", "Grouping"). Needs numpy.
"""

from __future__ import annotations

import random
from collections.abc import Callable

import numpy as np

from backend.ai.worker.errors import Cancelled

RECORD = np.dtype([("id", "<i8"), ("v", "<f4", (512,))])  # 2,056 bytes, as getFaceEmbeddings sends
NEIGHBOURS = 10
MIN_SIMILARITY = 0.5
MAX_GROUP = 2000  # larger groups are noise
ITERATIONS = 20
BLOCK = 128  # rows of the similarity matrix at a time (about 70 MB for 135,000 faces)


def parse_pages(pages: list[bytes]) -> tuple[np.ndarray, np.ndarray]:
    """Face IDs (int64) and embeddings (float32, one row each) from the binary pages."""
    parts = [np.frombuffer(p, dtype=RECORD) for p in pages]
    records = np.concatenate(parts) if parts else np.empty(0, RECORD)
    vectors = np.ascontiguousarray(records["v"])
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors /= np.where(norms == 0, 1, norms)
    return records["id"].copy(), vectors


def nearest(vectors: np.ndarray, k: int, cancelled: Callable[[], bool]) -> tuple[np.ndarray, np.ndarray]:
    """The `k` most similar other rows of each row: (indices, similarities)."""
    n = len(vectors)
    k = min(k, n - 1)
    idx = np.empty((n, k), np.int32)
    sim = np.empty((n, k), np.float32)
    for start in range(0, n, BLOCK):
        if cancelled():
            raise Cancelled
        block = vectors[start : start + BLOCK] @ vectors.T
        rows = np.arange(len(block))
        block[rows, start + rows] = -2.0  # not itself
        part = np.argpartition(block, n - k, axis=1)[:, n - k :]
        idx[start : start + len(block)] = part
        sim[start : start + len(block)] = np.take_along_axis(block, part, axis=1)
    return idx, sim


def group(
    ids: np.ndarray,
    vectors: np.ndarray,
    cancelled: Callable[[], bool] = lambda: False,
    *,
    k: int = NEIGHBOURS,
    min_similarity: float = MIN_SIMILARITY,
    max_group: int = MAX_GROUP,
    iterations: int = ITERATIONS,
    seed: int = 0,
) -> list[list[int]]:
    """Groups of two or more faces, as lists of face IDs. Faces in no group are left out."""
    n = len(ids)
    if n < 2:
        return []
    idx, sim = nearest(vectors, k, cancelled)
    src = np.repeat(np.arange(n, dtype=np.int64), idx.shape[1])
    dst = idx.ravel().astype(np.int64)
    weight = sim.ravel()
    keep = weight >= min_similarity
    src, dst, weight = src[keep], dst[keep], weight[keep]
    # both directions, one edge per pair (the larger weight; they are equal anyway)
    a = np.concatenate([src, dst])
    b = np.concatenate([dst, src])
    w = np.concatenate([weight, weight])
    key = a * n + b
    order = np.lexsort((-w, key))
    key, a, b, w = key[order], a[order], b[order], w[order]
    first = np.ones(len(key), bool)
    first[1:] = key[1:] != key[:-1]
    a, b, w = a[first], b[first], w[first]  # sorted by a, then b
    indptr = np.zeros(n + 1, np.int64)
    np.cumsum(np.bincount(a, minlength=n), out=indptr[1:])
    indptr_l, nbr, wts = indptr.tolist(), b.tolist(), w.tolist()

    labels = list(range(n))
    nodes = list(range(n))
    rng = random.Random(seed)
    for _ in range(iterations):
        rng.shuffle(nodes)
        changed = 0
        for count, i in enumerate(nodes):
            if count % 20000 == 0 and cancelled():
                raise Cancelled
            lo, hi = indptr_l[i], indptr_l[i + 1]
            if lo == hi:
                continue
            score: dict[int, float] = {}
            for t in range(lo, hi):
                lab = labels[nbr[t]]
                score[lab] = score.get(lab, 0.0) + wts[t]
            best = max(score, key=score.__getitem__)
            if best != labels[i] and score[best] > score.get(labels[i], 0.0):
                labels[i] = best
                changed += 1
        if not changed:
            break

    members: dict[int, list[int]] = {}
    for i, lab in enumerate(labels):
        members.setdefault(lab, []).append(i)
    ids_list = ids.tolist()
    return [
        [ids_list[i] for i in m] for m in members.values() if 2 <= len(m) <= max_group
    ]


def cluster_pages(pages: list[bytes], cancelled: Callable[[], bool]) -> list[list[int]]:
    ids, vectors = parse_pages(pages)
    return group(ids, vectors, cancelled)
