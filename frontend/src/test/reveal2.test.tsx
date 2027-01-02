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
import { listApi, useReveal, type RevealScope } from '../state/listNav';
import { useLive } from '../state/events';
import { gridApi, useNav } from '../state/nav';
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

/** Photos 1..1000. Person: multiples of 7; group: of 3; favourites: of 10; folder: even; set: of 5. */
function visible(f: Body['filter'] & { folder_id?: number; set_id?: number }): number[] {
  return Array.from({ length: TOTAL }, (_, i) => i + 1).filter(
    (id) => (!f.person_ids || id % 7 === 0) && (f.face_cluster_id === undefined || id % 3 === 0) && (!f.favourite || id % 10 === 0) && (f.folder_id === undefined || id % 2 === 0) && (f.set_id === undefined || id % 5 === 0),
  );
}

let queries: Body[] = [];
let goneGroups: number[] = [];
let startError = false;
let jumpDelay = 0;
/** The page above the window arrives this late (the grid then prepends it). */
let prevDelay = 0;
function server(path: string, opts: { body: Body }) {
  if (path === '/assets/timeline') return ok({ buckets: [{ period: '2024-01', count: 1000 }], undated_count: 0 });
  if (path === '/search') return ok({ items: [{ asset: item(1) }, { asset: item(2) }], semantic_status: 'used', people: [], other_words: 'dog', total: 2 });
  if (path !== '/assets/query') return ok({ items: [] });
  const b = opts.body;
  queries.push(b);
  if (b.filter.face_cluster_id !== undefined && goneGroups.includes(b.filter.face_cluster_id)) return fail(404, 'not_found');
  const list = visible(b.filter);
  const at = (from: number, to: number) => {
    const a = Math.max(0, from);
    return ok({ items: list.slice(a, to).map(item), next_cursor: to < list.length ? `n:${to}` : null, prev_cursor: a > 0 ? `p:${a}` : null });
  };
  if (b.cursor) {
    const [dir, n] = b.cursor.split(':');
    const i = Number(n);
    if (dir === 'p' && prevDelay > 0) {
      const r = at(i - SIZE, i);
      return new Promise((res) => setTimeout(() => res(r), prevDelay));
    }
    return dir === 'n' ? at(i, i + SIZE) : at(i - SIZE, i);
  }
  const s = b.start;
  if (!s) return at(0, SIZE);
  if ('asset_id' in s) {
    if (startError) return fail(500, 'internal_error');
    const i = list.indexOf(s['asset_id'] as number);
    if (i < 0) return fail(404, 'asset_not_in_list');
    if (jumpDelay > 0) {
      const r = at(i, i + SIZE);
      return new Promise((res) => setTimeout(() => res(r), jumpDelay));
    }
    return at(i, i + SIZE);
  }
  return at(0, SIZE);
}
function getter(path: string) {
  if (path === '/assets/{id}/similar') return ok({ items: [item(1), item(2)] });
  if (path === '/assets/{id}') return ok(item(1));
  return ok({ items: [] });
}

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  queries = [];
  goneGroups = [];
  startError = false;
  jumpDelay = 0;
  prevDelay = 0;
  post.mockImplementation(server);
  get.mockImplementation(getter);
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null, before: null, picked: [] });
  useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
  useReveal.setState({ request: null });
  useToasts.setState({ toasts: [] });
  useNav.setState({ viewerId: null, pendingScroll: null });
});
afterEach(() => {
  document.body.innerHTML = '';
});

const selected = () => [...useSelection.getState().ids];
async function settled() {
  await waitFor(() => expect(screen.getByTestId('grid')).toBeInTheDocument());
  await act(async () => {
    await new Promise((r) => setTimeout(r, 60));
  });
}
const refreshes = () => act(() => void useLive.setState((s) => ({ epoch: s.epoch + 1 })));

const STATES: [string, () => void][] = [
  ['all photos', () => undefined],
  ['a group shown', () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, face_cluster_id: 8 } })],
  ['a person shown', () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [3] } })],
  ['a folder', () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, folder_id: 4, include_subfolders: true } })],
  ['a set in set order', () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, set_id: 2 }, sort: 'set_order' })],
  ['similar photos', () => useBrowse.setState({ mode: 'similar', similarTo: 5 })],
  ['a search', () => useBrowse.setState({ search: 'dog' })],
  ['filters on', () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, favourite: true, folder_id: 4 } })],
  ['the viewer open', () => useNav.setState({ viewerId: 2 })],
];
/** Photos far from the top of their list: the scope's own, and one the scope's list does not hold. */
const SCOPES: [string, RevealScope, number][] = [
  ['all, far', { all: true }, 951],
  ['person, own photo', { person: 3 }, 994],
  ['person, suggested photo', { person: 3 }, 901],
  ['group, far', { group: 7 }, 900],
  ['group, other photo', { group: 7 }, 901],
];

describe('every chosen photo is shown, whatever the window shows', () => {
  for (const [stateName, setup] of STATES) {
    for (const [scopeName, scope, id] of SCOPES) {
      for (const open of [false, true]) {
        it(`${scopeName} (${open ? 'open' : 'select'}) from ${stateName}`, async () => {
          setup();
          render(<Library />);
          await settled();
          act(() => useReveal.getState().reveal(id, scope, open));
          await waitFor(() => expect(selected()).toEqual([id]), { timeout: 5000 });
          if (open || stateName === 'the viewer open') await waitFor(() => expect(useNav.getState().viewerId).toBe(id));
          await waitFor(() => expect(useReveal.getState().request).toBeNull());
          expect(useToasts.getState().toasts).toEqual([]);
        });
      }
    }
  }
});

describe('reveals under load', () => {
  it('five reveals in a row of far photos, with refreshes and loading going on', async () => {
    jumpDelay = 60;
    render(<Library />);
    await settled();
    const timer = setInterval(() => refreshes(), 40);
    try {
      for (const [id, scope] of [[951, { all: true }], [900, { group: 7 }], [994, { person: 3 }], [999, { group: 7 }], [850, { all: true }]] as [number, RevealScope][]) {
        act(() => useReveal.getState().reveal(id, scope));
        await waitFor(() => expect(selected()).toEqual([id]), { timeout: 5000 });
        // scrolling to the end asks for more photos
        act(() => void listApi.current?.pageDown());
      }
    } finally {
      clearInterval(timer);
    }
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('several reveals in a row, each needing a jump, with nothing else changing between them', async () => {
    render(<Library />);
    await settled();
    for (const id of [952, 953, 954, 955]) {
      act(() => useReveal.getState().reveal(id, { all: true }));
      await waitFor(() => expect(selected()).toEqual([id]), { timeout: 5000 });
      await waitFor(() => expect(useReveal.getState().request).toBeNull());
    }
    expect(useToasts.getState().toasts).toEqual([]);
  });
  it('a click then a double-click on far photos leave the photo selected and open', async () => {
    render(<Library />);
    await settled();
    for (const id of [952, 953]) {
      act(() => useReveal.getState().reveal(id, { all: true }));
      act(() => useReveal.getState().reveal(id, { all: true }, true));
      await waitFor(() => expect(useNav.getState().viewerId).toBe(id), { timeout: 5000 });
      expect(selected()).toEqual([id]);
      act(() => useNav.getState().setViewer(null));
    }
  });
  it('tokens are unique for the life of the app: a late clear of reveal A never touches reveal B', () => {
    const r = useReveal.getState();
    r.reveal(1, { all: true });
    const a = useReveal.getState().request!.token;
    r.clear(a);
    expect(useReveal.getState().request).toBeNull();
    r.reveal(1, { all: true });
    const b = useReveal.getState().request!.token;
    expect(b).not.toBe(a);
    r.clear(a); // A's late finish
    expect(useReveal.getState().request?.token).toBe(b);
  });
  it('the photo stays drawn and in view when the page above arrives after the jump', async () => {
    for (const delay of [0, 80, 400]) {
      prevDelay = delay;
      document.body.innerHTML = '';
      useBrowse.setState({ filter: { ...DEFAULT_FILTER }, mode: 'browse', similarTo: null });
      const r = render(<Library />);
      await settled();
      for (const id of [951, 700, 900]) {
        act(() => useReveal.getState().reveal(id, { all: true }));
        await waitFor(() => expect(selected()).toEqual([id]), { timeout: 5000 });
        await waitFor(() => expect(useReveal.getState().request).toBeNull());
        await new Promise((res) => setTimeout(res, delay + 150));
        expect(gridApi.current?.isVisible(id)).toBe(true);
      }
      r.unmount();
    }
  });
  it('the photo stays selected and in view when the page above arrives after more than 3 s', async () => {
    prevDelay = 3500;
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(900, { all: true }));
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 5000 });
    await waitFor(() => expect(useReveal.getState().request).toBeNull());
    await new Promise((res) => setTimeout(res, 3900));
    expect(selected()).toEqual([900]);
    expect(gridApi.current?.isVisible(900)).toBe(true);
  }, 15000);
  it('a newer reveal replaces one still on its way', async () => {
    jumpDelay = 300;
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(951, { all: true }));
    await new Promise((r) => setTimeout(r, 50));
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 5000 });
    await new Promise((r) => setTimeout(r, 500));
    expect(selected()).toEqual([900]);
  });
  it('a group rebuilt during the reveal: the photo is shown among all photos', async () => {
    jumpDelay = 200;
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBe(7));
    goneGroups = [7];
    await waitFor(() => expect(selected()).toEqual([900]), { timeout: 5000 });
    expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined();
    expect(useToasts.getState().toasts.map((x) => x.text)).not.toContain('That photo cannot be shown in this list.');
  });
  it('a server error on every list: the photo opens alone in the viewer, no message', async () => {
    startError = true;
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(900, { group: 7 }));
    await waitFor(() => expect(useNav.getState().viewerId).toBe(900), { timeout: 5000 });
    expect(useToasts.getState().toasts).toEqual([]);
    expect(useReveal.getState().request).toBeNull();
  });
  it('a photo the server does not know gets the message', async () => {
    get.mockImplementation((path: string) => (path === '/assets/{id}' ? fail(404, 'not_found') : getter(path)));
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(5000, { all: true }));
    await waitFor(() => expect(useToasts.getState().toasts.length).toBe(1));
    expect(useNav.getState().viewerId).toBeNull();
  });
});

describe('a face on a video shows the video', () => {
  for (const [name, scope, id] of [['all', { all: true }, 951], ['person', { person: 3 }, 994], ['group', { group: 7 }, 900]] as [string, RevealScope, number][]) {
    it(`${name}: from Photos only the list becomes Photos + videos and the video is selected`, async () => {
      render(<Library />);
      await settled();
      expect(useBrowse.getState().filter.media_kind).toBe('image');
      act(() => useReveal.getState().reveal(id, scope, false, true));
      await waitFor(() => expect(selected()).toEqual([id]), { timeout: 5000 });
      expect(useBrowse.getState().filter.media_kind).toBeUndefined();
      expect(useToasts.getState().toasts).toEqual([]);
    });
  }
  it('a photo face leaves Photos only as it is', async () => {
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(994, { person: 3 }));
    await waitFor(() => expect(selected()).toEqual([994]), { timeout: 5000 });
    expect(useBrowse.getState().filter.media_kind).toBe('image');
  });
  it('Videos only stays for a video face; a Photos + videos list already qualifies', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, media_kind: 'video', person_ids: [3] } });
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(994, { person: 3 }, false, true));
    await waitFor(() => expect(selected()).toEqual([994]), { timeout: 5000 });
    expect(useBrowse.getState().filter.media_kind).toBe('video');
    queries = [];
    act(() => useBrowse.setState({ filter: { versions: 'latest', person_ids: [3] } }));
    await settled();
    act(() => useReveal.getState().reveal(700, { person: 3 }, false, true));
    await waitFor(() => expect(selected()).toEqual([700]), { timeout: 5000 });
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', person_ids: [3] });
  });
  it('a double-click on a video face opens it in the viewer', async () => {
    render(<Library />);
    await settled();
    act(() => useReveal.getState().reveal(951, { all: true }, true, true));
    await waitFor(() => expect(useNav.getState().viewerId).toBe(951), { timeout: 5000 });
    expect(selected()).toEqual([951]);
  });
});
