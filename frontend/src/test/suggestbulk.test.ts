import { describe, expect, it } from 'vitest';

import { ApiError } from '../api/errors';
import type { Face } from '../api/types';
import { DECISION_CHUNK, faceBulkText, pickFaceRange, pickOfFace, runFaceBulk, strongFaces, summarizeFaces, type FaceOutcome, type FacePick } from '../lib/suggestBulk';

const face = (id: number, over: Partial<Face> = {}): Face =>
  ({ id, asset_id: id + 1000, box: { x: 0, y: 0, w: 1, h: 1 }, person_id: 5, person_name: 'Dana', person_status: 'suggested', match_score: 0.8, cluster_id: null, video_ms: null, video_track: null, decided_by: null, revision: 1, ...over }) as Face;

describe('picking suggested faces', () => {
  it('only a suggested face with a person can be picked', () => {
    expect(pickOfFace(face(1))).toMatchObject({ faceId: 1, personId: 5, personName: 'Dana', revision: 1 });
    expect(pickOfFace(face(2, { person_status: 'confirmed' }))).toBeNull();
    expect(pickOfFace(face(3, { person_id: null }))).toBeNull();
  });
  it('a range takes the suggested faces between two, both ends included, in list order', () => {
    const list = [face(1), face(2, { person_status: 'confirmed' }), face(3), face(4), face(5)];
    expect(pickFaceRange(list, 4, 1).map((p) => p.faceId)).toEqual([1, 3, 4]);
    expect(pickFaceRange(list, 99, 5).map((p) => p.faceId)).toEqual([5]);
    expect(pickFaceRange(list, 1, 99)).toEqual([]);
  });
});

describe('strong matches', () => {
  it('start at exactly 0.75; no score or a lower one is not strong', () => {
    const list = [face(1, { match_score: 0.75 }), face(2, { match_score: 0.7499 }), face(3, { match_score: 0.9 }), face(4, { match_score: null }), face(5, { match_score: 0.99, person_status: 'confirmed' })];
    expect(strongFaces(list).map((p) => p.faceId)).toEqual([1, 3]);
  });
});

describe('the summary', () => {
  it('has one line per person, most faces first, and the total', () => {
    const sel = new Map<number, FacePick>([face(1), face(2, { person_id: 6, person_name: 'Omer' }), face(3), face(4, { person_id: 6, person_name: 'Omer' }), face(5, { person_id: 6, person_name: 'Omer' })].map((f) => [f.id, pickOfFace(f)!]));
    const s = summarizeFaces(sel);
    expect(s.people).toEqual([
      { personId: 6, name: 'Omer', faces: 3 },
      { personId: 5, name: 'Dana', faces: 2 },
    ]);
    expect(s.faces).toBe(5);
  });
});

const picks = (n: number): FacePick[] => Array.from({ length: n }, (_, i) => pickOfFace(face(i + 1))!);
const all = (chunk: readonly FacePick[], result: FaceOutcome = 'applied') => chunk.map((p) => ({ face_id: p.faceId, result }));

describe('the run', () => {
  it('sends at most 500 faces per request and reports progress', async () => {
    const sizes: number[] = [];
    const progress: number[] = [];
    const r = await runFaceBulk(picks(1201), { send: async (c) => (sizes.push(c.length), all(c)), stopRequested: () => false, onProgress: (s) => progress.push(s) });
    expect(DECISION_CHUNK).toBe(500);
    expect(sizes).toEqual([500, 500, 201]);
    expect(progress).toEqual([0, 500, 1000, 1201]);
    expect(r).toMatchObject({ applied: 1201, stale: 0, stopped: null });
    expect(r.settled).toHaveLength(1201);
  });
  it('counts stale, merged and missing faces and still settles them', async () => {
    const r = await runFaceBulk(picks(4), {
      send: async (c) => [
        { face_id: c[0]!.faceId, result: 'applied' },
        { face_id: c[1]!.faceId, result: 'revision_conflict' },
        { face_id: c[2]!.faceId, result: 'person_merged' },
        { face_id: c[3]!.faceId, result: 'not_found' },
      ],
      stopRequested: () => false,
      onProgress: () => undefined,
    });
    expect(r).toMatchObject({ applied: 1, stale: 1, merged: 1, missing: 1, notRun: [] });
    const text = faceBulkText('confirm', r);
    expect(text).toContain('Confirmed 1 face.');
    expect(text).toContain('1 face changed meanwhile and were skipped.');
  });
  it('Stop between chunks leaves the rest selected', async () => {
    let stop = false;
    const r = await runFaceBulk(picks(1100), { send: async (c) => (stop = true, all(c)), stopRequested: () => stop, onProgress: () => undefined });
    expect(r.applied).toBe(500);
    expect(r.stopped).toBe('user');
    expect(r.notRun).toHaveLength(600);
  });
  it('a failing chunk stops the run and keeps its faces selected', async () => {
    let n = 0;
    const r = await runFaceBulk(picks(1000), {
      send: async (c) => {
        if (++n === 2) throw new ApiError('network', 0, 'offline');
        return all(c);
      },
      stopRequested: () => false,
      onProgress: () => undefined,
    });
    expect(r).toMatchObject({ applied: 500, stopped: 'offline' });
    expect(r.notRun).toHaveLength(500);
  });
  it('the refusal message says it cannot be undone', async () => {
    const r = await runFaceBulk(picks(2), { send: async (c) => all(c), stopRequested: () => false, onProgress: () => undefined });
    expect(faceBulkText('reject', r)).toContain('cannot be undone');
  });
});
