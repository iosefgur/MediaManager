import { describe, expect, it, vi } from 'vitest';

import { ApiError } from '../api/errors';
import { bulkResultText, leadingSuggested, pickOf, pickRange, reconcile, runBulk, summarize, type BulkDeps, type BulkItem, type PickableGroup } from '../lib/groupBulk';

const g = (id: number, person?: { id: number; name: string }, faces = 4): PickableGroup => ({
  id,
  face_count: faces,
  suggestion: person ? { person_id: person.id, person_name: person.name } : null,
});
const dana = { id: 5, name: 'Dana' };
const omer = { id: 6, name: 'Omer' };
const item = (id: number, personId = 5, faceCount = 4): BulkItem => ({ id, personId, personName: 'Dana', faceCount });

function deps(over: Partial<BulkDeps> = {}): BulkDeps {
  return {
    action: 'confirm',
    send: vi.fn(async () => ({ changed: 4, skipped: 0 })),
    suggestedNow: () => 5,
    replaced: () => false,
    stopRequested: () => false,
    onProgress: vi.fn(),
    ...over,
  };
}

describe('selecting groups', () => {
  const list = [g(1, dana), g(2), g(3, omer), g(4, dana), g(5)];

  it('a range holds every group between the two, named or not, whichever way it is drawn', () => {
    expect(pickRange(list, 1, 4).map((x) => x.id)).toEqual([1, 2, 3, 4]);
    expect(pickRange(list, 4, 1).map((x) => x.id)).toEqual([1, 2, 3, 4]);
    expect(pickRange(list, 99, 3).map((x) => x.id)).toEqual([3]);
    expect(pickRange(list, 1, 99)).toEqual([]);
  });

  it('"all suggested" ends at the first group without a suggestion', () => {
    expect(leadingSuggested(list).map((x) => x.id)).toEqual([1]);
    expect(leadingSuggested([g(1, dana), g(2, omer)]).map((x) => x.id)).toEqual([1, 2]);
    expect(leadingSuggested([g(1)])).toEqual([]);
  });

  it('keeps the person and the face count that were seen', () => {
    expect(pickOf(g(1, dana, 7))).toEqual({ personId: 5, personName: 'Dana', faceCount: 7 });
    expect(pickOf(g(2))).toEqual({ personId: null, personName: '', faceCount: 4 });
  });

  it('counts groups and faces per person', () => {
    const s = summarize(
      new Map([
        [1, { personId: 5, personName: 'Dana', faceCount: 4 }],
        [2, { personId: 6, personName: 'Omer', faceCount: 10 }],
        [3, { personId: 5, personName: 'Dana', faceCount: 3 }],
      ]),
    );
    expect(s.people).toEqual([
      { personId: 6, name: 'Omer', groups: 1, faces: 10 },
      { personId: 5, name: 'Dana', groups: 2, faces: 7 },
    ]);
    expect([s.groups, s.faces]).toEqual([3, 17]);
  });

  it('drops a group whose suggestion changed or went, keeps one that is only further down', () => {
    const sel = new Map([
      [1, { personId: 5, personName: 'Dana', faceCount: 4 }],
      [3, { personId: 5, personName: 'Dana', faceCount: 4 }],
      [4, { personId: 5, personName: 'Dana', faceCount: 4 }],
      [9, { personId: 5, personName: 'Dana', faceCount: 4 }],
    ]);
    // 1 unchanged, 3 now Omer, 4 none, 9 not loaded.
    const items = [g(1, dana), g(3, omer), g(4)];
    const more = reconcile(sel, items, false);
    expect([...more.selection.keys()]).toEqual([1, 9]);
    expect(more.dropped).toEqual([3, 4]);
    expect(reconcile(sel, items, true).dropped).toEqual([3, 4, 9]);
  });
});

describe('a bulk run', () => {
  it('sends one group at a time, in order, with the person that was seen', async () => {
    let inFlight = 0;
    let most = 0;
    const calls: [number, number][] = [];
    const send = vi.fn(async (i: BulkItem) => {
      inFlight++;
      most = Math.max(most, inFlight);
      calls.push([i.id, i.personId as number]);
      await Promise.resolve();
      inFlight--;
      return { changed: i.faceCount, skipped: 1 };
    });
    const progress = vi.fn();
    const r = await runBulk([item(3, 5, 2), item(1, 6, 3), item(2, 5, 4)], deps({ send, onProgress: progress, suggestedNow: (id) => ({ 3: 5, 1: 6, 2: 5 })[id] ?? null }));
    expect(calls).toEqual([[3, 5], [1, 6], [2, 5]]);
    expect(most).toBe(1);
    expect(r).toMatchObject({ done: [3, 1, 2], faces: 9, skippedFaces: 3, stopped: null, failed: [], changed: [] });
    expect(progress.mock.calls.map((c) => c[0])).toEqual([0, 1, 2, 3]);
  });

  it('skips a group whose suggestion changed before the run, or that left the list, and never sends it', async () => {
    const send = vi.fn(async (_i: BulkItem) => ({ changed: 1, skipped: 0 }));
    const now: Record<number, number | null> = { 1: 6, 2: null, 3: 5 };
    const r = await runBulk([item(1), item(2), item(3), item(4)], deps({ send, suggestedNow: (id) => now[id] }));
    expect(send.mock.calls.map((c) => (c[0] as BulkItem).id)).toEqual([3]);
    expect(r.changed).toEqual([1, 2, 4]);
    expect(r.done).toEqual([3]);
  });

  it('skips a group whose suggestion changes while the run is on, and reports it', async () => {
    const now: Record<number, number | null> = { 1: 5, 2: 5, 3: 5 };
    const send = vi.fn(async (i: BulkItem) => {
      // The rerun of the suggestions arrives after the first answer and moves group 2.
      if (i.id === 1) now[2] = 6;
      return { changed: 1, skipped: 0 };
    });
    const r = await runBulk([item(1), item(2), item(3)], deps({ send, suggestedNow: (id) => now[id] }));
    expect(send.mock.calls.map((c) => (c[0] as BulkItem).id)).toEqual([1, 3]);
    expect(r).toMatchObject({ done: [1, 3], changed: [2], stopped: null });
    expect(bulkResultText('confirm', r)).toContain('suggestion changed: 1');
  });

  it('stops after the request in flight and leaves the rest untouched', async () => {
    let stop = false;
    const send = vi.fn(async () => {
      stop = true;
      return { changed: 4, skipped: 0 };
    });
    const r = await runBulk([item(1), item(2), item(3)], deps({ send, stopRequested: () => stop }));
    expect(send).toHaveBeenCalledTimes(1);
    expect(r).toMatchObject({ done: [1], notRun: [2, 3], stopped: 'user' });
  });

  it('keeps failed groups to try again and goes on with the others', async () => {
    const send = vi.fn(async (i: BulkItem) => {
      if (i.id === 2) throw new ApiError('validation_failed', 422, 'no');
      return { changed: 4, skipped: 0 };
    });
    const r = await runBulk([item(1), item(2), item(3)], deps({ send }));
    expect(r).toMatchObject({ done: [1, 3], failed: [2], stopped: null });
    expect(bulkResultText('confirm', r)).toBe('Named 8 faces in 2 groups. Failed: 1 group. They stay selected.');
  });

  it('stops after several failures in a row', async () => {
    const send = vi.fn(async () => {
      throw new ApiError('forbidden', 403, 'no');
    });
    const r = await runBulk(Array.from({ length: 9 }, (_, i) => item(i + 1)), deps({ send }));
    expect(send).toHaveBeenCalledTimes(5);
    expect(r.stopped).toBe('errors');
    expect(r.notRun).toHaveLength(4);
  });

  it('stops when the server cannot be reached, and does not count the rest as failed', async () => {
    const send = vi.fn(async (i: BulkItem) => {
      if (i.id === 2) throw new ApiError('network', 0, 'down');
      return { changed: 4, skipped: 0 };
    });
    const r = await runBulk([item(1), item(2), item(3), item(4)], deps({ send }));
    expect(send).toHaveBeenCalledTimes(2);
    expect(r).toMatchObject({ done: [1], failed: [], notRun: [2, 3, 4], stopped: 'offline' });
    expect(bulkResultText('confirm', r)).toContain('no connection');
  });

  it('stops when the session ended (401)', async () => {
    const send = vi.fn(async () => {
      throw new ApiError('unauthenticated', 401, 'no');
    });
    const r = await runBulk([item(1), item(2)], deps({ send }));
    expect(send).toHaveBeenCalledTimes(1);
    expect(r).toMatchObject({ failed: [], stopped: 'signed_out', notRun: [1, 2] });
  });

  it('counts a group that no longer exists as gone, not failed', async () => {
    const send = vi.fn(async (i: BulkItem) => (i.id === 1 ? null : { changed: 4, skipped: 0 }));
    const r = await runBulk([item(1), item(2)], deps({ send }));
    expect(r).toMatchObject({ gone: [1], done: [2], failed: [], stopped: null });
  });

  it('stops when the groups were rebuilt', async () => {
    let rebuilt = false;
    const send = vi.fn(async () => {
      rebuilt = true;
      return { changed: 4, skipped: 0 };
    });
    const r = await runBulk([item(1), item(2), item(3)], deps({ send, replaced: () => rebuilt }));
    expect(send).toHaveBeenCalledTimes(1);
    expect(r).toMatchObject({ stopped: 'replaced', notRun: [2, 3] });
  });

  it('words a No answer without naming faces', () => {
    const r = { done: [1, 2], gone: [], changed: [], failed: [], notRun: [], faces: 0, skippedFaces: 0, stopped: null };
    expect(bulkResultText('reject', r)).toBe('Said no to 2 groups.');
  });

  it('tries a 503 once more after a pause, then goes on as if nothing happened', async () => {
    let calls = 0;
    const send = vi.fn(async (_i: BulkItem) => {
      if (++calls === 1) throw new ApiError('unknown', 503, 'busy');
      return { changed: 4, skipped: 0 };
    });
    const pause = vi.fn(async (_ms: number) => undefined);
    const r = await runBulk([item(1), item(2)], deps({ send, pause }));
    expect(pause).toHaveBeenCalledWith(1000);
    expect(send).toHaveBeenCalledTimes(3);
    expect(r).toMatchObject({ done: [1, 2], stopped: null, failed: [] });
  });

  it('stops with "server is busy" when the retry gets 503 again, not "no connection"', async () => {
    const send = vi.fn(async (_i: BulkItem) => {
      throw new ApiError('unknown', 503, 'busy');
    });
    const r = await runBulk([item(1), item(2)], deps({ send, pause: async () => undefined }));
    expect(send).toHaveBeenCalledTimes(2);
    expect(r).toMatchObject({ stopped: 'busy', notRun: [1, 2], failed: [] });
    const text = bulkResultText('confirm', r);
    expect(text).toContain('the server is busy');
    expect(text).not.toContain('no connection');
  });

  it('does not retry a lost connection, and says "stay selected" only when they do', async () => {
    const send = vi.fn(async (_i: BulkItem) => {
      throw new ApiError('network', 0, 'down');
    });
    const r = await runBulk([item(1), item(2)], deps({ send }));
    expect(send).toHaveBeenCalledTimes(1);
    expect(bulkResultText('confirm', r)).toContain('They stay selected.');
    const left = bulkResultText('confirm', r, true);
    expect(left).toContain('Not finished: 2 groups.');
    expect(left).not.toContain('stay selected');
  });
});
