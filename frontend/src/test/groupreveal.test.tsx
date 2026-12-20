import { act, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Body = { filter: { person_ids?: number[]; favourite?: boolean; face_cluster_id?: number }; sort: string; cursor?: string; start?: Record<string, unknown>; limit: number };
const post = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({ ...(await orig<object>()), api: { POST: post, GET: get, PUT: vi.fn() } }));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));

import type { AssetSummary } from '../api/types';
import { Library } from '../components/Library';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useReveal } from '../state/listNav';
import { useLive } from '../state/events';
import { useNav } from '../state/nav';
import { useSelection } from '../state/selection';
import { useToasts } from '../state/toast';

class RO {
  observe() {}
  disconnect() {}
  unobserve() {}
}
vi.stubGlobal('ResizeObserver', RO);

const TOTAL = 1000;
const SIZE = 200;
const item = (id: number): AssetSummary =>
  ({ id, asset_type: 'image', width: 10, height: 10, taken_at: '2024-01-01T00:00:00', taken_precision: 'day', edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null }) as AssetSummary;

const ok = (data: unknown) => Promise.resolve({ data, response: new Response('{}', { status: 200 }) });
const fail = (status: number, code: string) => Promise.resolve({ error: { code, message: code }, response: new Response('{}', { status }) });

/** Photos 1..1000, newest first. A person's photos are the multiples of 7, favourites the multiples of 10. */
function visible(filter: Body['filter']): number[] {
  return Array.from({ length: TOTAL }, (_, i) => i + 1).filter((id) => (!filter.person_ids || id % 7 === 0) && (filter.face_cluster_id === undefined || id % 3 === 0) && (!filter.favourite || id % 10 === 0));
}

let queries: Body[] = [];
let oldServer = false;
/** Pages before the first are never answered, so the window keeps a gap above it. */
let holdPrev = false;
/** A slow jump to one photo, like the real library. */
let jumpDelay = 0;
let jumpTarget = 0;
/** Group ids the server no longer knows (rebuilt): 404 not_found. */
let goneGroups: number[] = [];
function server(path: string, opts: { body: Body }) {
  if (path === '/assets/timeline') return ok({ buckets: [{ period: '2024-01', count: 600 }, { period: '2023-05', count: 395 }], undated_count: 5 });
  if (path !== '/assets/query') return ok({ items: [] });
  const b = opts.body;
  queries.push(b);
  if (b.filter.face_cluster_id !== undefined && goneGroups.includes(b.filter.face_cluster_id)) return fail(404, 'not_found');
  const list = visible(b.filter);
  const at = (from: number, to: number) => {
    const a = Math.max(0, from);
    const page: Record<string, unknown> = { items: list.slice(a, to).map(item), next_cursor: to < list.length ? `n:${to}` : null };
    if (!oldServer) page['prev_cursor'] = a > 0 ? `p:${a}` : null;
    return ok(page);
  };
  if (b.cursor) {
    const [dir, n] = b.cursor.split(':');
    const i = Number(n);
    if (dir === 'p' && holdPrev) return new Promise(() => undefined);
    return dir === 'n' ? at(i, i + SIZE) : at(i - SIZE, i);
  }
  const s = b.start;
  if (!s) return at(0, SIZE);
  if ('asset_id' in s) {
    const i = list.indexOf(s['asset_id'] as number);
    if (jumpDelay > 0 && i >= 0 && s['asset_id'] === jumpTarget) {
      const r = at(i, i + SIZE);
      return new Promise((res) => setTimeout(() => res(r), jumpDelay));
    }
    return i < 0 ? fail(404, 'asset_not_in_list') : at(i, i + SIZE);
  }
  if ('at' in s && s['at'] === 'end') return at(list.length - SIZE, list.length);
  return at(600, 600 + SIZE);
}

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  queries = [];
  oldServer = false;
  holdPrev = false;
  jumpDelay = 0;
  goneGroups = [];
  post.mockImplementation(server);
  get.mockResolvedValue({ data: { items: [] }, response: new Response('{}', { status: 200 }) });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
  useReveal.setState({ request: null });
  useToasts.setState({ toasts: [] });
  useNav.setState({ viewerId: null, pendingScroll: null });
});
afterEach(() => {
  document.body.innerHTML = '';
});

const selected = () => [...useSelection.getState().ids];
/** Wait until the page has nothing loading: the first page is in and no request is outstanding. */
async function settled(n: number) {
  await waitFor(() => expect(queries.length).toBeGreaterThanOrEqual(n));
  await waitFor(() => expect(screen.getByTestId('grid')).toBeInTheDocument());
}


describe('a face of a group leads to its photo', () => {
  it('shows the group, then selects a photo beyond the first page', async () => {
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBe(7));
    await waitFor(() => expect(selected()).toEqual([900]));
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('selects a photo on the first page', async () => {
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(30, { group: 7 }, true));
    await waitFor(() => expect(useNav.getState().viewerId).toBe(30));
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('works when another group is already shown', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, face_cluster_id: 8 } });
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(selected()).toEqual([900]));
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('a suggested face (all photos) leaves a shown group, person or similar view', async () => {
    for (const state of [{ filter: { ...DEFAULT_FILTER, face_cluster_id: 8 } }, { filter: { ...DEFAULT_FILTER, person_ids: [3] } }, { filter: { ...DEFAULT_FILTER }, mode: 'similar' as const, similarTo: 5 }, { filter: { ...DEFAULT_FILTER, favourite: true } }]) {
      document.body.innerHTML = '';
      useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
      useBrowse.setState({ mode: 'browse', similarTo: null, ...state });
      const r = render(<Library />);
      await settled(1);
      act(() => useReveal.getState().reveal(901, { all: true }));
      await waitFor(() => expect(selected()).toEqual([901]));
      expect(useBrowse.getState().filter).toEqual(DEFAULT_FILTER);
      expect(useToasts.getState().toasts).toEqual([]);
      r.unmount();
    }
  });
  const refreshes = (_times: number) => act(() => void useLive.setState((s) => ({ epoch: s.epoch + 1 })));

  it('survives live refreshes while a slow jump is on its way', async () => {
    jumpDelay = 500;
    jumpTarget = 900;
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBe(7));
    await waitFor(() => expect(queries.some((q) => q.start && 'asset_id' in q.start && q.start['asset_id'] === 900)).toBe(true));
    refreshes(1);
    await new Promise((r) => setTimeout(r, 100));
    refreshes(1);
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 4000 });
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('survives a refresh that lands the first page before the jump page', async () => {
    jumpDelay = 300;
    jumpTarget = 30;
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(30, { group: 7 }));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBe(7));
    refreshes(1);
    await waitFor(() => expect(selected()).toEqual([30]), { timeout: 4000 });
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('a person reveal beyond the first page survives refreshes too', async () => {
    jumpDelay = 500;
    jumpTarget = 693;
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(693, { person: 3 }));
    await waitFor(() => expect(useBrowse.getState().filter.person_ids).toEqual([3]));
    refreshes(1);
    await new Promise((r) => setTimeout(r, 100));
    refreshes(1);
    await waitFor(() => expect(selected()).toEqual([693]), { timeout: 4000 });
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('survives live refreshes that keep coming while the jump runs', async () => {
    jumpDelay = 400;
    jumpTarget = 900;
    render(<Library />);
    await settled(1);
    const timer = setInterval(() => refreshes(1), 120);
    try {
      act(() => useReveal.getState().reveal(900, { group: 7 }));
      await waitFor(() => expect(selected()).toEqual([900]), { timeout: 4000 });
    } finally {
      clearInterval(timer);
    }
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('shows the photo among all photos when the group was rebuilt before the click', async () => {
    goneGroups = [7];
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 4000 });
    expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined();
    expect(useToasts.getState().toasts.map((x) => x.text)).not.toContain('That photo cannot be shown in this list.');
  });
  it('shows the photo among all photos when the group is rebuilt while the jump is on its way', async () => {
    jumpDelay = 300;
    jumpTarget = 900;
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBe(7));
    goneGroups = [7];
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 4000 });
    expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined();
  });
});
