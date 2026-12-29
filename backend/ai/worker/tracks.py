"""Faces of one video into tracks, and the clearest faces of each track (the worker's video method).

docs/architecture.md, "Faces in videos", Faces: faces of all frames are grouped by cosine similarity
(average linkage, merge while the average similarity is at least `LINK_MIN`; two faces of one frame
never in one track). Of each track the 2 or 3 clearest are kept, at least 1 s apart; a track seen in
one frame keeps one face. Tracks are numbered from 0 in the order of their first appearance.

The method is the worker's, like grouping: not part of the model version, reported as `config.VIDEO_METHOD`.
Needs numpy. The thresholds are starting values for the 50-video trial.
"""

from __future__ import annotations

import numpy as np

LINK_MIN = 0.5  # average cosine similarity needed to join two groups
KEEP_PER_TRACK = 3
MIN_GAP_MS = 1000  # faces kept from one track are at least this far apart in the video
MAX_FACES = 300  # the result limit (completeJob)
MAX_CANDIDATES = 1200  # more faces than this: only the clearest take part (bounds time and memory)

# Video-only filters, applied by `FaceEngine.video_faces` before the faces get here.
MIN_FACE_PIXELS = 32  # shorter side of the box in the frame (photos: 24)
MIN_SHARPNESS = 12.0  # variance of the Laplacian of the face, 64 x 64 grey; blur below this is dropped
SHARP_HALF = 60.0  # sharpness at which the sharpness part of `clarity` reaches one half
SIZE_FULL = 160.0  # pixels from which size no longer adds to `clarity`


def clarity(face: dict) -> float:
    """How clear a face is: detection score, size and sharpness. Higher is clearer."""
    size = min(face["px"], SIZE_FULL) / SIZE_FULL
    sharp = face["sharp"] / (face["sharp"] + SHARP_HALF)
    return float(face["detection_score"]) * size * sharp


def group_faces(vectors: np.ndarray, frames: list[int]) -> list[list[int]]:
    """Average linkage on cosine similarity with a cannot-link between faces of one frame.

    `vectors` has unit rows. Returns groups of row numbers. n^2 memory, one merge per step."""
    n = len(vectors)
    if n == 0:
        return []
    sim = (vectors @ vectors.T).astype(np.float64)
    size = np.ones(n)
    alive = np.ones(n, bool)
    members: list[list[int]] = [[i] for i in range(n)]
    frame_sets: list[set[int]] = [{f} for f in frames]
    f_arr = np.asarray(frames)
    sim[f_arr[:, None] == f_arr[None, :]] = -2.0  # one frame: never one track (also the diagonal)
    while True:
        flat = int(np.argmax(sim))
        a, b = divmod(flat, n)
        if sim[a, b] < LINK_MIN:
            break
        # average linkage: the new row is the size-weighted mean of the two rows
        merged = (size[a] * sim[a] + size[b] * sim[b]) / (size[a] + size[b])
        shared = frame_sets[a] & frame_sets[b]
        blocked = a == b or bool(shared)
        if blocked:  # cannot happen (those pairs are -2), kept as a guard against a loop
            sim[a, b] = sim[b, a] = -2.0
            continue
        # a cannot-link (-2) with either part stays a cannot-link
        merged[(sim[a] <= -2.0) | (sim[b] <= -2.0)] = -2.0
        sim[a, :] = merged
        sim[:, a] = merged
        sim[a, a] = -2.0
        sim[b, :] = -2.0
        sim[:, b] = -2.0
        size[a] += size[b]
        alive[b] = False
        members[a] += members[b]
        members[b] = []
        frame_sets[a] |= frame_sets[b]
    return [m for m, ok in zip(members, alive, strict=True) if ok and m]


def pick_clearest(faces: list[dict], limit: int = KEEP_PER_TRACK) -> list[dict]:
    """The clearest faces of one track, at least `MIN_GAP_MS` apart (best first)."""
    kept: list[dict] = []
    for f in sorted(faces, key=lambda f: (-clarity(f), f["ms"], f["frame"])):
        if all(abs(f["ms"] - k["ms"]) >= MIN_GAP_MS for k in kept):
            kept.append(f)
            if len(kept) == limit:
                break
    return kept


def build_tracks(candidates: list[dict]) -> list[dict]:
    """Result `faces` of `detect_video_faces` from the faces found in the frames.

    Each candidate: `frame` (index), `ms`, `box`, `detection_score`, `embedding`, `px`, `sharp`."""
    if not candidates:
        return []
    pool = sorted(candidates, key=lambda f: -clarity(f))[:MAX_CANDIDATES]
    vectors = np.asarray([f["embedding"] for f in pool], np.float32)
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    vectors /= np.where(norms == 0, 1, norms)
    tracks = [
        pick_clearest([pool[i] for i in group]) for group in group_faces(vectors, [f["frame"] for f in pool])
    ]
    tracks = [t for t in tracks if t]
    if sum(len(t) for t in tracks) > MAX_FACES:  # keep the clearest tracks whole, as far as they fit
        tracks.sort(key=lambda t: -max(clarity(f) for f in t))
        kept: list[list[dict]] = []
        room = MAX_FACES
        for t in tracks:
            if len(t) <= room:
                kept.append(t)
                room -= len(t)
        tracks = kept
    tracks.sort(key=lambda t: min((f["ms"], f["frame"]) for f in t))  # order of first appearance
    out: list[dict] = []
    for number, t in enumerate(tracks):
        for f in sorted(t, key=lambda f: (f["ms"], f["frame"])):
            out.append(
                {
                    "frame": f["frame"],
                    "track": number,
                    "box": f["box"],
                    "detection_score": f["detection_score"],
                    "embedding": f["embedding"],
                }
            )
    out.sort(key=lambda f: (f["frame"], f["track"]))
    return out
