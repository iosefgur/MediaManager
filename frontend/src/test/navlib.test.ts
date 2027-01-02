import { beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: post, GET: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));

import { ServerTooOldError, errorMessage } from '../api/errors';
import type { AssetSummary } from '../api/types';
import { browsePage } from '../data/queries';
import { buildStrip, currentOf, labelStep, monthsFit } from '../lib/dateStrip';
import { buildRows } from '../lib/gridRows';
import { captureAnchor, restoreAnchor } from '../lib/keepPosition';
import { countInfo, countText, listMedia } from '../lib/listCount';
import { scopeIsPlain, scopeShown } from '../state/listNav';
import { DEFAULT_FILTER } from '../lib/filter';
import { useSelection } from '../state/selection';

const item = (id: number): AssetSummary =>
  ({ id, asset_type: 'image', width: 10, height: 10, taken_at: '2024-01-01T00:00:00', taken_precision: 'day', edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null }) as AssetSummary;

describe('keeping the view where it is when photos are added above', () => {
  const GAP = 3;
  const CELL = 100;
  const HEADER = 40;
  const list = (from: number, n: number) => Array.from({ length: n }, (_, i) => item(from + i));

  it('puts the photo at the top back at the same offset', () => {
    const before = list(100, 40);
    const rowsBefore = buildRows(before, 4, false);
    // Scrolled 1.5 rows down: the photo at the top is the one in row 1, 51 px above the edge... 
    const top = (CELL + GAP) * 1 + 30;
    const anchor = captureAnchor(rowsBefore, before, top, CELL, GAP, HEADER)!;
    expect(anchor.id).toBe(104);
    expect(anchor.offset).toBe(-30);
    // 20 photos (5 rows) appear above.
    const after = [...list(80, 20), ...before];
    const rowsAfter = buildRows(after, 4, false);
    expect(restoreAnchor(rowsAfter, after, anchor, CELL, GAP, HEADER)).toBe(top + 5 * (CELL + GAP));
  });

  it('accounts for day headers, and gives null when the photo is gone', () => {
    const grouped = [item(1), item(2)];
    const rows = buildRows(grouped, 4, true);
    expect(rows[0]!.kind).toBe('header');
    const anchor = captureAnchor(rows, grouped, 10, CELL, GAP, HEADER)!;
    expect(anchor.id).toBe(1);
    expect(anchor.offset).toBe(HEADER - 10);
    expect(restoreAnchor(rows, grouped, anchor, CELL, GAP, HEADER)).toBe(10);
    expect(restoreAnchor(rows, [item(9)], anchor, CELL, GAP, HEADER)).toBeNull();
    expect(captureAnchor([], [], 0, CELL, GAP, HEADER)).toBeNull();
  });

  it('moves the keyboard cursor and the anchor down with the photos', () => {
    useSelection.setState({ ids: new Set([5]), cursor: 3, anchor: 3 });
    useSelection.getState().shift(50);
    expect(useSelection.getState().cursor).toBe(53);
    expect(useSelection.getState().anchor).toBe(53);
    expect([...useSelection.getState().ids]).toEqual([5]);
    useSelection.setState({ anchor: null });
    useSelection.getState().shift(2);
    expect(useSelection.getState().anchor).toBeNull();
  });
});

describe('counts in the title bar', () => {
  it('browse: the total from the timeline; unknown until it is in', () => {
    expect(countText(countInfo({ mode: 'browse', search: false, total: 90210, loaded: 200, more: true }))).toBe('90,210 photos');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 1, loaded: 1, more: false }))).toBe('1 photo');
    expect(countInfo({ mode: 'browse', search: false, total: null, loaded: 200, more: true })).toEqual({ kind: 'unknown' });
  });
  it('similar: best N; search: best N only when the list is full', () => {
    expect(countText(countInfo({ mode: 'similar', search: false, total: null, loaded: 200, more: false }))).toBe('Best 200');
    expect(countText(countInfo({ mode: 'browse', search: true, total: 5, loaded: 500, more: false }))).toBe('Best 500');
    expect(countText(countInfo({ mode: 'browse', search: true, total: 5, loaded: 12, more: false }))).toBe('12 photos');
  });
  it('duplicates: the loaded count with + while more exist', () => {
    expect(countText(countInfo({ mode: 'duplicates', search: false, total: null, loaded: 200, more: true }))).toBe('200+ photos');
    expect(countText(countInfo({ mode: 'duplicates', search: false, total: null, loaded: 230, more: false }))).toBe('230 photos');
    expect(countText(null)).toBe('');
  });
});

describe('date strip arithmetic', () => {
  const buckets = [
    { period: '2019-06', count: 3 },
    { period: '2019-01', count: 1 },
    { period: '2021-12', count: 2 },
    { period: '2020-02', count: 0 },
  ];
  it('lists years in the order of the sort, newest first or oldest first', () => {
    expect(buildStrip(buckets, 'taken_desc').map((y) => y.year)).toEqual(['2021', '2019']);
    const asc = buildStrip(buckets, 'taken_asc');
    expect(asc.map((y) => y.year)).toEqual(['2019', '2021']);
    expect(asc[0]!.months.map((m) => m.period)).toEqual(['2019-01', '2019-06']);
    expect(asc[0]!.count).toBe(4);
    expect(buildStrip(buckets, 'taken_desc')[1]!.months.map((m) => m.period)).toEqual(['2019-06', '2019-01']);
  });
  it('knows where the view is', () => {
    expect(currentOf('2019-06-14')).toEqual({ year: '2019', month: '2019-06', undated: false });
    expect(currentOf('undated').undated).toBe(true);
    expect(currentOf(null)).toEqual({ year: null, month: null, undated: false });
  });
  it('thins the labels for 30 years in a small strip and shows every label for a few', () => {
    expect(labelStep(600, 30)).toBe(1);
    expect(labelStep(300, 30)).toBe(2);
    expect(labelStep(150, 30)).toBe(4);
    expect(labelStep(600, 1)).toBe(1);
    expect(monthsFit(600, 1)).toBe(true);
    expect(monthsFit(600, 30)).toBe(false);
  });
});

describe('paging through the server', () => {
  beforeEach(() => post.mockReset());
  const ok = (data: object) => Promise.resolve({ data, response: { ok: true } });

  it('sends start for a new window and a cursor (never both) to read on', async () => {
    post.mockImplementation(() => ok({ items: [item(7)], next_cursor: 'n', prev_cursor: 'p' }));
    const fetch = browsePage({ versions: 'latest' }, 'taken_desc');
    const signal = new AbortController().signal;
    const first = await fetch(null, signal, { period: '2019-06' });
    expect(first).toEqual({ items: [item(7)], next: 'n', prev: 'p' });
    expect(post.mock.calls[0]![1].body).toMatchObject({ start: { period: '2019-06' }, sort: 'taken_desc' });
    expect(post.mock.calls[0]![1].body.cursor).toBeUndefined();
    await fetch('p', signal, { period: 'ignored' });
    expect(post.mock.calls[1]![1].body.cursor).toBe('p');
    expect(post.mock.calls[1]![1].body.start).toBeUndefined();
  });

  it('fails with a clear message when the server sends no prev_cursor', async () => {
    post.mockImplementation(() => ok({ items: [item(1)], next_cursor: null }));
    const err = await browsePage({ versions: 'latest' }, 'taken_desc')(null, new AbortController().signal).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ServerTooOldError);
    expect(errorMessage(err)).toMatch(/older than this app/);
  });

  it('fails when a server that does not know start answers from the top', async () => {
    post.mockImplementation(() => ok({ items: [item(1)], next_cursor: null, prev_cursor: null }));
    const err = await browsePage({ versions: 'latest' }, 'taken_desc')(null, new AbortController().signal, { asset_id: 9 }).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ServerTooOldError);
  });
});

describe('scopes of a face', () => {
  it('knows when the person or group is already shown, with or without other filters', () => {
    expect(scopeShown({ ...DEFAULT_FILTER, person_ids: [3], favourite: true }, { person: 3 })).toBe(true);
    expect(scopeShown({ ...DEFAULT_FILTER, person_ids: [3, 4] }, { person: 3 })).toBe(false);
    expect(scopeShown({ ...DEFAULT_FILTER, face_cluster_id: 8 }, { group: 8 })).toBe(true);
    expect(scopeShown({ ...DEFAULT_FILTER }, { group: 8 })).toBe(false);
    expect(scopeShown({ ...DEFAULT_FILTER, tag_ids: [1] }, { all: true })).toBe(false);
    expect(scopeShown({ ...DEFAULT_FILTER }, { all: true })).toBe(true);
    expect(scopeShown({ ...DEFAULT_FILTER, face_cluster_id: 8 }, { all: true })).toBe(false);
  });
  it('knows when no other filter is on', () => {
    expect(scopeIsPlain({ ...DEFAULT_FILTER, person_ids: [3] }, { person: 3 })).toBe(true);
    expect(scopeIsPlain({ ...DEFAULT_FILTER, person_ids: [3], favourite: true }, { person: 3 })).toBe(false);
    expect(scopeIsPlain({ ...DEFAULT_FILTER }, { all: true })).toBe(true);
    expect(scopeIsPlain({ ...DEFAULT_FILTER, undated: true }, { all: true })).toBe(false);
  });
});

describe('count words follow the kind of list', () => {
  it('videos only, photos + videos, photos only', () => {
    expect(countText(countInfo({ mode: 'browse', search: false, total: 0, loaded: 0, more: false, media: listMedia('video') }))).toBe('0 videos');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 1, loaded: 0, more: false, media: listMedia('video') }))).toBe('1 video');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 5, loaded: 0, more: false, media: listMedia('all') }))).toBe('5 photos and videos');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 1, loaded: 0, more: false, media: listMedia(undefined) }))).toBe('1 photo or video');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 0, loaded: 0, more: false, media: listMedia('image') }))).toBe('0 photos');
    expect(countText({ kind: 'found', n: 0, min: false, shown: 0, media: 'video' })).toBe('0 videos');
  });
});
