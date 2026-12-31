/**
 * Search scenarios through the real Library and search box, against a fake server that really applies
 * the query and the filter to one fixed, invented library of 30 photos. Each scenario checks the exact
 * requests, the exact count shown and the exact photo ids shown, in order. See agents.md section 8:
 * never change an expected result here to make a test pass.
 *
 * The library (id 1 is the newest photo, id 30 the oldest; "newest first" is therefore 1, 2, 3, ...):
 * - descriptions: "fossil" on 3 and 9, "lighthouse" on 15 and 16, "snapshot" on 1..24
 * - tags: beach 2 5 8 11, fossil 9 14, ocean (weak match only) none, Hebrew tag חוף on 20 21
 * - places: Haifa on 4 5 6; file names img_<1000+id>.jpg
 * - people: Dana 1 2 3 4 5, Eli 4 5 6 7, אורי 21, Noa Levi (id 4) 10 11, Noa Katz (id 5) 12
 * - folders: 1 holds 1..10, 2 holds 11..20, 3 holds 21..30; set 1 holds 2 8 14 20; group 7 holds 3 9 15
 * - rating is id % 6; a photo is shown once per day, id 1 on 2024-06-30 down to id 30 on 2024-06-01
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Filter = {
  person_ids?: number[];
  person_any?: number[][];
  face_cluster_id?: number;
  folder_id?: number;
  set_id?: number;
  taken_from?: string;
  taken_to?: string;
  min_rating?: number;
  favourite?: boolean;
  versions?: string;
};
type Body = { query?: string; filter?: Filter; sort?: string; limit?: number; include_weak?: boolean; cursor?: string; start?: unknown };
const post = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({ ...(await orig<object>()), api: { POST: post, GET: get, PUT: vi.fn() } }));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));

import type { AssetSummary } from '../api/types';
import { Header } from '../components/Header';
import { Library } from '../components/Library';
import { SearchReading } from '../components/SearchReading';
import { personNames } from '../data/personNames';
import { plain } from '../lib/peopleText';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useLive } from '../state/events';
import { goBack, goForward, startNavHistory, useNav } from '../state/nav';
import { useNames } from '../state/names';
import { useSelection } from '../state/selection';
import { useSession } from '../state/session';
import { useToasts } from '../state/toast';

class RO {
  observe() {}
  disconnect() {}
  unobserve() {}
}
vi.stubGlobal('ResizeObserver', RO);
// A tall window, so the grid draws every photo of the small library.
Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 1000 });
Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 20000 });

// ---------------------------------------------------------------- the invented library
interface Photo {
  id: number;
  day: string;
  file: string;
  description: string;
  tags: string[];
  place: string;
  people: number[];
  folder: number;
  sets: number[];
  group?: number;
  rating: number;
}
const range = (a: number, b: number) => Array.from({ length: b - a + 1 }, (_, i) => a + i);
const PEOPLE: Record<number, string> = { 1: 'Dana', 2: 'Eli', 3: 'אורי', 4: 'Noa Levi', 5: 'Noa Katz' };
const ON: Record<number, number[]> = { 1: [1, 2, 3, 4, 5], 2: [4, 5, 6, 7], 3: [21], 4: [10, 11], 5: [12] };
const TAGS: Record<string, number[]> = { beach: [2, 5, 8, 11], fossil: [9, 14], חוף: [20, 21] };
const WEAK: Record<string, number[]> = { ocean: [2, 8] };
const PHOTOS: Photo[] = range(1, 30).map((id) => ({
  id,
  day: new Date(Date.UTC(2024, 5, 30 - (id - 1))).toISOString().slice(0, 10),
  file: `img_${1000 + id}.jpg`,
  description: [id === 3 || id === 9 ? 'a fossil' : '', id === 15 || id === 16 ? 'a lighthouse' : '', id <= 24 ? 'a snapshot' : ''].join(' ').trim(),
  tags: Object.entries(TAGS).filter(([, ids]) => ids.includes(id)).map(([k]) => k),
  place: [4, 5, 6].includes(id) ? 'Haifa' : '',
  people: Object.keys(ON).map(Number).filter((p) => ON[p]!.includes(id)),
  folder: id <= 10 ? 1 : id <= 20 ? 2 : 3,
  sets: [2, 8, 14, 20].includes(id) ? [1] : [],
  ...([3, 9, 15].includes(id) ? { group: 7 } : {}),
  rating: id % 6,
}));
const summary = (p: Photo) =>
  ({ id: p.id, asset_type: 'image', width: 10, height: 10, taken_at: `${p.day}T10:00:00`, taken_precision: 'day', edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: p.rating || null }) as AssetSummary;

function passes(p: Photo, f: Filter = {}): boolean {
  if (f.person_ids && !f.person_ids.every((id) => p.people.includes(id))) return false;
  if (f.person_any && !f.person_any.every((any) => any.some((id) => p.people.includes(id)))) return false;
  if (f.face_cluster_id !== undefined && p.group !== f.face_cluster_id) return false;
  if (f.folder_id !== undefined && p.folder !== f.folder_id) return false;
  if (f.set_id !== undefined && !p.sets.includes(f.set_id)) return false;
  if (f.taken_from && p.day < f.taken_from) return false;
  if (f.taken_to && p.day > f.taken_to) return false;
  if (f.min_rating && p.rating < f.min_rating) return false;
  return true;
}
const strongMatch = (p: Photo, word: string) => [p.file, p.description, p.place, ...p.tags].some((x) => x.toLowerCase().includes(word.toLowerCase()));
const byDay = (sort: string | undefined, ids: number[]) => (sort === 'taken_asc' ? [...ids].sort((a, b) => b - a) : [...ids].sort((a, b) => a - b));

// ---------------------------------------------------------------- the fake server
type Semantic = 'used' | 'worker_offline' | 'timeout' | 'not_ready';
interface Server {
  semantic: Semantic;
  cap: number;
  /** Faults for the checks of the suite itself. */
  noResults: boolean;
  failFirstResults: boolean;
  /** Called before a results request (limit above 1) answers; a promise holds the answer back. */
  gate: ((body: Body, signal: AbortSignal) => Promise<void>) | null;
}
let server: Server;
let sent: { path: string; body: Body; aborted: () => boolean }[] = [];

const ok = (data: unknown) => Promise.resolve({ data, response: new Response('{}', { status: 200 }) });
const fail = (status: number, code: string) => Promise.resolve({ error: { code, message: code }, response: new Response('{}', { status }) });

const NAMES: Record<string, number[]> = { dana: [1], eli: [2], אורי: [3], noa: [4, 5] };
function read(query: string) {
  const words = query.split(/[\s,]+/).filter(Boolean);
  const people = words.filter((w) => NAMES[w.toLowerCase()]).map((w) => ({ text: w, persons: NAMES[w.toLowerCase()]!.map((id) => ({ id, name: PEOPLE[id]! })), person_count: NAMES[w.toLowerCase()]!.length }));
  return { people, other: words.filter((w) => !NAMES[w.toLowerCase()]) };
}

function search(body: Body) {
  const { people, other } = read(body.query ?? '');
  const base = PHOTOS.filter((p) => passes(p, body.filter) && people.every((g) => g.persons.some((x) => p.people.includes(x.id))));
  const strong = base.filter((p) => other.every((w) => strongMatch(p, w)));
  const semantic = server.semantic;
  const weakIds = semantic === 'used' && other.length > 0 ? base.filter((p) => !strong.includes(p) && other.every((w) => (WEAK[w.toLowerCase()] ?? []).includes(p.id))).map((p) => p.id) : [];
  const scoreOf = (p: Photo) => other.reduce((n, w) => n + [p.file, p.description, p.place, ...p.tags].filter((x) => x.toLowerCase().includes(w.toLowerCase())).length, 0);
  let ids = strong.map((p) => p.id);
  if (body.include_weak) ids = [...ids, ...weakIds];
  if (body.sort === 'best') ids.sort((a, b) => scoreOf(PHOTOS[b - 1]!) - scoreOf(PHOTOS[a - 1]!) || a - b);
  else ids = byDay(body.sort, ids);
  const limit = Math.min(body.limit ?? 500, server.cap);
  return {
    items: ids.slice(0, limit).map((id) => ({ asset: summary(PHOTOS[id - 1]!) })),
    semantic_status: semantic,
    people,
    other_words: other.join(' '),
    total: ids.length,
    total_is_minimum: false,
    weak_count: body.include_weak ? 0 : weakIds.length,
  };
}

async function postHandler(path: string, opts: { body: Body; signal?: AbortSignal }) {
  const signal = opts.signal ?? new AbortController().signal;
  sent.push({ path, body: opts.body, aborted: () => signal.aborted });
  const b = opts.body;
  if (path === '/search') {
    if ((b.limit ?? 0) > 1) {
      if (server.noResults) return ok({ items: [], semantic_status: 'used', people: [], other_words: '', total: 0, weak_count: 0 });
      if (server.failFirstResults) {
        server.failFirstResults = false;
        return fail(500, 'internal');
      }
      await server.gate?.(b, signal);
      if (signal.aborted) throw new DOMException('aborted', 'AbortError');
    }
    return ok(search(b));
  }
  if (path === '/assets/timeline') {
    const n = PHOTOS.filter((p) => passes(p, b.filter)).length;
    return ok({ buckets: n ? [{ period: '2024-06', count: n }] : [], undated_count: 0 });
  }
  if (path === '/assets/query') {
    const ids = byDay(b.sort, PHOTOS.filter((p) => passes(p, b.filter)).map((p) => p.id));
    return ok({ items: ids.map((id) => summary(PHOTOS[id - 1]!)), next_cursor: null, prev_cursor: null });
  }
  return ok({ items: [] });
}
function getHandler(path: string) {
  if (path === '/people') return ok({ items: Object.entries(PEOPLE).map(([id, name]) => ({ id: Number(id), name })) });
  if (path === '/duplicates') return ok({ items: [3, 9].map((id) => ({ asset: summary(PHOTOS[id - 1]!), files: [{}, {}] })), next_cursor: null });
  if (path === '/assets/{id}/similar') return ok({ items: [12, 13].map((id) => summary(PHOTOS[id - 1]!)) });
  return ok({ items: [] });
}

// ---------------------------------------------------------------- driving the app
const ORIGINAL = useBrowse.getState();
let stopNav: (() => void) | null = null;
let clock = 1_000_000;
beforeEach(() => {
  useBrowse.setState(ORIGINAL, true);
  server = { semantic: 'used', cap: 500, noResults: false, failFirstResults: false, gate: null };
  sent = [];
  post.mockReset();
  get.mockReset();
  post.mockImplementation(postHandler);
  get.mockImplementation(getHandler);
  localStorage.clear();
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', searchSort: 'taken_desc', includeWeak: false, before: null, picked: [], mode: 'browse', similarTo: null });
  useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
  useToasts.setState({ toasts: [] });
  useNav.setState({ viewerId: null, pendingScroll: null });
  useLive.setState({ peopleEpoch: 0, epoch: 0, groupsReplaced: 0 });
  useSession.setState({ server: 'http://srv.invalid', user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
  useNames.setState({ folders: { 1: { name: '2009', parent: null }, 2: { name: '2010', parent: null }, 3: { name: '2011', parent: null } }, sets: { 1: 'Trip' } });
  personNames.clear();
  Object.entries(PEOPLE).forEach(([id, n]) => personNames.set(Number(id), n));
  vi.spyOn(Date, 'now').mockImplementation(() => clock);
});
afterEach(() => {
  stopNav?.();
  stopNav = null;
  vi.restoreAllMocks();
  document.body.innerHTML = '';
});

const shown = () => screen.queryAllByTestId('grid-cell').map((c) => Number(c.id.replace('cell-', '')));
const countText = () => screen.getByTestId('library-count').textContent ?? '';
const resultRequests = () => sent.filter((r) => r.path === '/search' && (r.body.limit ?? 0) > 1).map((r) => r.body);
const readRequests = () => sent.filter((r) => r.path === '/search' && r.body.limit === 1).map((r) => r.body);
const listRequests = () => sent.filter((r) => r.path === '/assets/query').map((r) => r.body);
const LATEST = { versions: 'latest', media_kind: 'image' } as const;
const heading = () => plain(screen.getByRole('heading', { level: 1 }).textContent ?? '');
const text = (id: string) => plain(screen.getByTestId(id).textContent ?? '');
const INITIAL = { filter: LATEST, sort: 'taken_desc', limit: 200 };

function app() {
  render(
    <>
      <Header />
      <Library />
    </>,
  );
}
/** Type a search and press Enter in the real search box. */
async function type(text: string) {
  clock += 5000;
  const box = screen.getByTestId('search-input') as HTMLInputElement;
  await userEvent.clear(box);
  await userEvent.type(box, `${text}{Enter}`);
}
async function listShows(ids: number[], count: string) {
  await waitFor(() => expect(shown()).toEqual(ids));
  await waitFor(() => expect(countText()).toBe(count));
}
const photos = (n: number) => (n === 1 ? '1 photo' : `${n} photos`);
const step = () => {
  clock += 5000;
};

// ---------------------------------------------------------------- the scenarios
/** One scenario: starts the app, drives it and checks it. `fault` is only used by the checks of the suite itself. */
type Scenario = () => Promise<void>;

const keyword = (word: string, ids: number[]): Scenario => async () => {
  app();
  await type(word);
  await listShows(ids, photos(ids.length));
  expect(resultRequests()).toEqual([{ query: word, filter: LATEST, limit: 500, sort: 'taken_desc' }]);
  // The only list request is the one for the list that was shown before the search.
  expect(listRequests()).toEqual([INITIAL]);
};

const SCENARIOS: Record<string, Scenario> = {
  'keyword in a description': keyword('fossil', [3, 9, 14]),
  'tag': keyword('beach', [2, 5, 8, 11]),
  'place': keyword('Haifa', [4, 5, 6]),
  'file name': keyword('img_1012', [12]),
  'description only': keyword('lighthouse', [15, 16]),
  'Hebrew keyword': keyword('חוף', [20, 21]),

  'one person is a names-only search: one list request with the person, no ranked request': async () => {
    app();
    await type('Dana');
    await listShows([1, 2, 3, 4, 5], photos(5));
    expect(resultRequests()).toEqual([]);
    expect(readRequests()).toEqual([{ query: 'Dana', limit: 1 }]);
    expect(listRequests()).toEqual([INITIAL, { filter: { ...LATEST, person_any: [[1]] }, sort: 'taken_desc', limit: 200 }]);
  },

  'two people together': async () => {
    app();
    await type('Dana Eli');
    await listShows([4, 5], photos(2));
    expect(listRequests()).toEqual([INITIAL, { filter: { ...LATEST, person_any: [[1], [2]] }, sort: 'taken_desc', limit: 200 }]);
  },

  'Hebrew name': async () => {
    app();
    await type('אורי');
    await listShows([21], photos(1));
  },

  'person plus word is ranked and the word narrows the person': async () => {
    app();
    await type('Dana beach');
    await listShows([2, 5], photos(2));
    expect(resultRequests()).toEqual([{ query: 'Dana beach', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
  },

  'an unclear name lists all fitting people, picking one keeps that person': async () => {
    app();
    await type('Noa');
    await listShows([10, 11, 12], photos(3));
    expect(listRequests().at(-1)).toEqual({ filter: { ...LATEST, person_any: [[4, 5]] }, sort: 'taken_desc', limit: 200 });
  },

  'an unclear name with a word: pick one person, the search for the word stays with that person': async () => {
    app();
    await type('Noa snapshot');
    await waitFor(() => expect(screen.getAllByTestId('search-pick').length).toBe(2));
    await listShows([10, 11, 12], photos(3));
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    await listShows([10, 11], photos(2));
    expect(useBrowse.getState().search).toBe('snapshot');
    expect(resultRequests().at(-1)).toEqual({ query: 'snapshot', filter: { ...LATEST, person_ids: [4] }, limit: 500, sort: 'taken_desc' });
    expect(heading()).toBe('Results for “snapshot”');
  },

  'nothing found': async () => {
    app();
    await type('zzzz');
    await listShows([], photos(0));
    expect(screen.getByText('No photos match.')).toBeInTheDocument();
  },

  'weak match only: nothing strong, then show the weak ones': async () => {
    app();
    await type('ocean');
    await listShows([], photos(0));
    expect(resultRequests()).toEqual([{ query: 'ocean', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    await userEvent.click(await screen.findByTestId('search-weak'));
    await listShows([2, 8], photos(2));
    expect(resultRequests().at(-1)).toEqual({ query: 'ocean', filter: LATEST, limit: 500, sort: 'taken_desc', include_weak: true });
    await userEvent.click(await screen.findByTestId('search-weak-off'));
    await listShows([], photos(0));
  },

  'sort orders: newest first, oldest first, best match': async () => {
    app();
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    act(() => useBrowse.getState().setSearchSort('taken_asc'));
    await listShows(range(1, 24).reverse(), photos(24));
    act(() => useBrowse.getState().setSearchSort('best'));
    await listShows(range(1, 24), photos(24));
    expect(resultRequests().map((r) => r.sort)).toEqual(['taken_desc', 'taken_asc', 'best']);
  },

  'best match puts the photo that matches in more places first': async () => {
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    act(() => useBrowse.getState().setSearchSort('best'));
    // 9 matches in its description and its tag, 3 and 14 once each.
    await listShows([9, 3, 14], photos(3));
  },

  'search history runs an earlier search again': async () => {
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    await type('Haifa');
    await listShows([4, 5, 6], photos(3));
    const box = screen.getByTestId('search-input');
    await userEvent.clear(box);
    await userEvent.click(box);
    const items = await screen.findAllByTestId('search-history-item');
    expect(items.map((i) => i.textContent)).toEqual(['Haifa', 'fossil']);
    await userEvent.click(items[1]!);
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests().map((r) => r.query)).toEqual(['fossil', 'Haifa', 'fossil']);
  },

  'a second search while the first loads: only the second is shown, the first is cancelled': async () => {
    let release: () => void = () => undefined;
    server.gate = (b) => (b.query === 'fossil' ? new Promise<void>((r) => (release = r)) : Promise.resolve());
    app();
    await type('fossil');
    await waitFor(() => expect(resultRequests()).toHaveLength(1));
    await type('Haifa');
    await listShows([4, 5, 6], photos(3));
    release();
    await act(async () => undefined);
    expect(shown()).toEqual([4, 5, 6]);
    expect(sent.find((r) => r.body.query === 'fossil' && (r.body.limit ?? 0) > 1)!.aborted()).toBe(true);
  },

  'the same text again sends nothing new and keeps the list': async () => {
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    const n = sent.length;
    await type('fossil');
    await act(async () => undefined);
    expect(sent.length).toBe(n);
    expect(shown()).toEqual([3, 9, 14]);
  },

  'after a person was chosen, a keyword covers all photos and offers the person': async () => {
    app();
    act(() => useBrowse.getState().showPerson(2));
    await listShows([4, 5, 6, 7], photos(4));
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    expect(resultRequests()).toEqual([{ query: 'snapshot', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    expect(text('search-only-scope')).toBe('Only photos of Eli');
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([4, 5, 6, 7], photos(4));
    expect(resultRequests().at(-1)).toEqual({ query: 'snapshot', filter: { ...LATEST, person_ids: [2] }, limit: 500, sort: 'taken_desc' });
    expect(heading()).toBe('Results for “snapshot” in photos of Eli');
    await userEvent.click(screen.getByTestId('search-all-photos'));
    await listShows(range(1, 24), photos(24));
    expect(resultRequests().at(-1)).toEqual({ query: 'snapshot', filter: LATEST, limit: 500, sort: 'taken_desc' });
  },

  'after a group was chosen, a keyword is not looked for only inside the group': async () => {
    app();
    act(() => useBrowse.getState().showGroup(7));
    await listShows([3, 9, 15], photos(3));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    expect(resultRequests()).toEqual([{ query: 'beach', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    expect(screen.queryByText('No photos match.')).toBeNull();
    expect(text('search-only-scope')).toBe('Only in this group');
    // Inside the group nothing matches: the search is limited, and says so.
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([], photos(0));
    expect(screen.getByText(/The search is limited/)).toBeInTheDocument();
    expect(heading()).toBe('Results for “beach” in one group of unnamed faces');
    await userEvent.click(screen.getByTestId('search-all-photos'));
    await listShows([2, 5, 8, 11], photos(4));
  },

  'after a folder was chosen: all photos, then only the folder, then all again': async () => {
    app();
    act(() => useBrowse.getState().chooseFolder(2));
    await listShows(range(11, 20), photos(10));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    expect(text('search-only-scope')).toBe('Only in folder 2010');
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([11], photos(1));
    expect(resultRequests().at(-1)).toEqual({ query: 'beach', filter: { ...LATEST, folder_id: 2, include_subfolders: true }, limit: 500, sort: 'taken_desc' });
    expect(heading()).toBe('Results for “beach” in folder 2010');
    await userEvent.click(screen.getByTestId('search-all-photos'));
    await listShows([2, 5, 8, 11], photos(4));
  },

  'after a set was chosen': async () => {
    app();
    act(() => useBrowse.getState().openSet(1));
    await listShows([2, 8, 14, 20], photos(4));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    expect(resultRequests()).toEqual([{ query: 'beach', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([2, 8], photos(2));
    expect(heading()).toBe('Results for “beach” in set Trip');
  },

  'after a date filter: the search covers all dates, the filter is offered': async () => {
    app();
    act(() => useBrowse.getState().patchFilter({ taken_from: '2024-06-25' }));
    await listShows(range(1, 6), photos(6));
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    expect(resultRequests()).toEqual([{ query: 'snapshot', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    expect(text('search-only-scope')).toBe('Only in the previous filter');
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows(range(1, 6), photos(6));
    expect(resultRequests().at(-1)!.filter).toEqual({ ...LATEST, taken_from: '2024-06-25' });
  },

  'after a rating filter': async () => {
    app();
    act(() => useBrowse.getState().patchFilter({ min_rating: 5 }));
    await listShows([5, 11, 17, 23, 29], photos(5));
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    expect(resultRequests()).toEqual([{ query: 'snapshot', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([5, 11, 17, 23], photos(4));
  },

  'after a saved view': async () => {
    app();
    act(() => useBrowse.getState().applyView({ ...LATEST, folder_id: 3 }, 'taken_asc'));
    await listShows(range(21, 30).reverse(), photos(10));
    await type('חוף');
    await listShows([20, 21], photos(2));
    expect(resultRequests()).toEqual([{ query: 'חוף', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
  },

  'after the duplicates list': async () => {
    app();
    act(() => useBrowse.getState().setMode('duplicates'));
    await waitFor(() => expect(shown()).toEqual([3, 9]));
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests()).toEqual([{ query: 'fossil', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    expect(useBrowse.getState().mode).toBe('browse');
  },

  'after similar photos': async () => {
    app();
    act(() => useBrowse.getState().showSimilar(12));
    await waitFor(() => expect(shown()).toEqual([12, 13]));
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests()).toEqual([{ query: 'fossil', filter: LATEST, limit: 500, sort: 'taken_desc' }]);
    expect(screen.queryByTestId('search-only-scope')).toBeNull();
  },

  'a second search covers all photos again; the limit chosen before is offered, not kept': async () => {
    app();
    act(() => useBrowse.getState().chooseFolder(2));
    await type('beach');
    await userEvent.click(await screen.findByTestId('search-only-scope'));
    await listShows([11], photos(1));
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests().at(-1)).toEqual({ query: 'fossil', filter: LATEST, limit: 500, sort: 'taken_desc' });
    expect(text('search-only-scope')).toBe('Only in folder 2010');
  },

  'a filter set during a search narrows it and stays until a new text': async () => {
    app();
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    act(() => useBrowse.getState().patchFilter({ taken_from: '2024-06-25' }));
    await listShows(range(1, 6), photos(6));
    expect(heading()).toBe('Results for “snapshot” with filters');
    await userEvent.click(screen.getByTestId('search-all-photos'));
    await listShows(range(1, 24), photos(24));
  },

  'Back and Forward move between the folder and the search': async () => {
    stopNav = startNavHistory();
    app();
    step();
    act(() => useBrowse.getState().chooseFolder(2));
    await listShows(range(11, 20), photos(10));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    step();
    act(() => goBack());
    await listShows(range(11, 20), photos(10));
    expect(useBrowse.getState().search).toBe('');
    step();
    act(() => goForward());
    await listShows([2, 5, 8, 11], photos(4));
    expect(useBrowse.getState().filter).toEqual(LATEST);
    expect(text('search-only-scope')).toBe('Only in folder 2010');
  },

  'clearing the search returns to the folder that was shown before it': async () => {
    app();
    act(() => useBrowse.getState().chooseFolder(2));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }));
    await listShows(range(11, 20), photos(10));
    expect(useBrowse.getState().before).toBeNull();
  },

  'clearing a search that began on all photos shows all photos': async () => {
    app();
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }));
    await listShows(range(1, 30), photos(30));
  },

  'people events during a search do not reload the list or lose the selection': async () => {
    app();
    await type('snapshot');
    await listShows(range(1, 24), photos(24));
    act(() => useSelection.getState().only(5, 4));
    const before = { results: resultRequests().length, reads: readRequests().length };
    act(() => {
      for (let i = 0; i < 20; i++) useLive.setState((s) => ({ peopleEpoch: s.peopleEpoch + 1 }));
    });
    await act(async () => undefined);
    expect(resultRequests().length).toBe(before.results);
    expect(readRequests().length).toBe(before.reads);
    expect(shown()).toEqual(range(1, 24));
    expect([...useSelection.getState().ids]).toEqual([5]);
  },

  'a failed first request shows the error and Retry brings the results': async () => {
    server.failFirstResults = true;
    app();
    await type('fossil');
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests()).toHaveLength(2);
  },

  'worker off: the words are still found by text and the page says the meaning search is off': async () => {
    server.semantic = 'worker_offline';
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(screen.getByTestId('search-semantic')).toHaveTextContent('unavailable while the AI worker is off');
  },

  'worker off: a weak-only search finds nothing and offers nothing': async () => {
    server.semantic = 'worker_offline';
    app();
    await type('ocean');
    await listShows([], photos(0));
    expect(screen.queryByTestId('search-weak')).toBeNull();
  },

  'meaning search timed out': async () => {
    server.semantic = 'timeout';
    app();
    await type('Haifa');
    await listShows([4, 5, 6], photos(3));
    expect(screen.getByTestId('search-semantic')).toBeInTheDocument();
  },

  'meaning search not ready': async () => {
    server.semantic = 'not_ready';
    app();
    await type('Haifa');
    await listShows([4, 5, 6], photos(3));
    expect(screen.getByTestId('search-semantic')).toBeInTheDocument();
  },

  'more results than the server lists: shows the best ones and says how many were found': async () => {
    server.cap = 10;
    app();
    await type('snapshot');
    await listShows(range(1, 10), 'Best 10 of 24');
  },

  'a picked person belongs to the old search: the next search still offers the folder, not the person': async () => {
    app();
    act(() => useBrowse.getState().chooseFolder(2));
    await type('Noa snapshot');
    await waitFor(() => expect(screen.getAllByTestId('search-pick').length).toBe(2));
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    await listShows([10, 11], photos(2));
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(resultRequests().at(-1)).toEqual({ query: 'fossil', filter: LATEST, limit: 500, sort: 'taken_desc' });
    expect(text('search-only-scope')).toBe('Only in folder 2010');
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([14], photos(1));
    expect(resultRequests().at(-1)!.filter).toEqual({ ...LATEST, folder_id: 2, include_subfolders: true });
  },

  'only in the folder, then a pick: Search all photos keeps the pick and offers the folder again': async () => {
    app();
    act(() => useBrowse.getState().chooseFolder(2));
    await type('Noa snapshot');
    await userEvent.click(await screen.findByTestId('search-only-scope'));
    await waitFor(() => expect(screen.getAllByTestId('search-pick').length).toBe(2));
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    await listShows([11], photos(1));
    expect(resultRequests().at(-1)!.filter).toEqual({ ...LATEST, folder_id: 2, include_subfolders: true, person_ids: [4] });
    expect(heading()).toBe('Results for “snapshot” in folder 2010');
    await userEvent.click(screen.getByTestId('search-all-photos'));
    await listShows([10, 11], photos(2));
    expect(resultRequests().at(-1)!.filter).toEqual({ ...LATEST, person_ids: [4] });
    expect(text('search-only-scope')).toBe('Only in folder 2010');
    await userEvent.click(screen.getByTestId('search-only-scope'));
    await listShows([11], photos(1));
    expect(resultRequests().at(-1)!.filter).toEqual({ ...LATEST, folder_id: 2, include_subfolders: true, person_ids: [4] });
    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }));
    await listShows(range(11, 20), photos(10));
    expect(useBrowse.getState().filter).toEqual({ ...LATEST, folder_id: 2, include_subfolders: true });
  },

  'a person who is both in the old scope and picked stays part of the scope': async () => {
    app();
    act(() => useBrowse.getState().showPerson(4));
    await type('Noa snapshot');
    await userEvent.click(await screen.findByTestId('search-only-scope'));
    await waitFor(() => expect(screen.getAllByTestId('search-pick').length).toBe(2));
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    await listShows([10, 11], photos(2));
    expect(heading()).toBe('Results for “snapshot” in photos of Noa Levi');
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    expect(text('search-only-scope')).toBe('Only photos of Noa Levi');
  },

  'a group that is gone while only offered is dropped with a message, the search stays': async () => {
    app();
    act(() => useBrowse.getState().showGroup(7));
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    act(() => useLive.setState((s) => ({ groupsReplaced: s.groupsReplaced + 1 })));
    await waitFor(() => expect(screen.queryByTestId('search-only-scope')).toBeNull());
    expect(useBrowse.getState().search).toBe('beach');
    expect(useToasts.getState().toasts.map((x) => x.text)).toEqual(['That group of faces was rebuilt, so the search does not use it any more.']);
    expect(shown()).toEqual([2, 5, 8, 11]);
  },

  'a group that is gone while limiting the search is dropped, the search stays': async () => {
    app();
    act(() => useBrowse.getState().showGroup(7));
    await type('fossil');
    await userEvent.click(await screen.findByTestId('search-only-scope'));
    await listShows([3, 9], photos(2));
    act(() => useLive.setState((s) => ({ groupsReplaced: s.groupsReplaced + 1 })));
    await listShows([3, 9, 14], photos(3));
    expect(useBrowse.getState().search).toBe('fossil');
    expect(useBrowse.getState().filter).toEqual(LATEST);
  },
};

describe('search scenarios', () => {
  for (const [name, run] of Object.entries(SCENARIOS)) it(name, run, 20000);

  it('has the scenarios it promises', () => {
    expect(Object.keys(SCENARIOS)).toHaveLength(45);
  });
});

describe('the reading of an unclear name keeps earlier picks', () => {
  it('two unclear names: the first pick stays after the second', async () => {
    useBrowse.setState({ search: 'x' });
    const info = (people: { text: string; persons: { id: number; name: string }[]; personCount: number }[]) => ({ query: 'x', status: 'not_needed' as const, reads: true, people, otherWords: '', count: 0, total: 0, totalIsMinimum: false, weakCount: 0, limit: 500 });
    const two = [
      { text: 'noa', persons: [{ id: 4, name: 'Noa Levi' }, { id: 5, name: 'Noa Katz' }], personCount: 2 },
      { text: 'dana', persons: [{ id: 1, name: 'Dana' }, { id: 2, name: 'Eli' }], personCount: 2 },
    ];
    const { rerender } = render(<SearchReading search="x" info={info(two)} />);
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    expect(useBrowse.getState().filter.person_ids).toEqual([4]);
    expect(useBrowse.getState().search).toBe('dana');
    expect(useBrowse.getState().picked).toEqual([4]);
    rerender(<SearchReading search="dana" info={{ ...info([two[1]!]), query: 'dana' }} />);
    await userEvent.click(screen.getAllByTestId('search-pick')[1]!);
    expect(useBrowse.getState().filter.person_ids).toEqual([4, 2]);
    // Nothing is left to search for: the two people are now simply the chosen filter.
    expect(useBrowse.getState().search).toBe('');
    expect(useBrowse.getState().picked).toEqual([]);
    fireEvent.click(document.body);
  });
});

describe('Enter in the search box sends the search once', () => {
  const searches = () => sent.filter((r) => r.path === '/search').map((r) => ({ query: r.body.query, limit: r.body.limit }));

  it('typing and Enter: one read and one ranked request', async () => {
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    await new Promise((r) => setTimeout(r, 100));
    expect(searches()).toEqual([
      { query: 'fossil', limit: 1 },
      { query: 'fossil', limit: 500 },
    ]);
  }, 20000);

  it('a history entry chosen with the arrows and Enter: one read and one ranked request', async () => {
    localStorage.setItem('x', 'x');
    app();
    await type('fossil');
    await listShows([3, 9, 14], photos(3));
    sent.length = 0;
    const box = screen.getByTestId('search-input') as HTMLInputElement;
    await userEvent.clear(box);
    await userEvent.type(box, '{ArrowDown}{Enter}');
    await listShows([3, 9, 14], photos(3));
    await new Promise((r) => setTimeout(r, 100));
    // The same text again changes nothing: no new request at all.
    expect(searches()).toEqual([]);
    await type('beach');
    await listShows([2, 5, 8, 11], photos(4));
    sent.length = 0;
    await userEvent.clear(box);
    await userEvent.type(box, '{ArrowDown}{ArrowDown}{Enter}');
    await listShows([3, 9, 14], photos(3));
    await new Promise((r) => setTimeout(r, 100));
    expect(searches()).toEqual([
      { query: 'fossil', limit: 1 },
      { query: 'fossil', limit: 500 },
    ]);
  }, 20000);
});

// ---------------------------------------------------------------- the suite catches faults
describe('the suite catches faults', () => {
  const group = SCENARIOS['after a group was chosen, a keyword is not looked for only inside the group']!;

  it('catches a search that keeps the old filter (the reported fault)', async () => {
    // The old setSearch: keeps filter, sort and everything else.
    useBrowse.setState({ setSearch: (search: string) => useBrowse.setState({ search, mode: 'browse', includeWeak: false }) });
    await expect(group()).rejects.toThrow();
  }, 20000);

  it('catches a results request that is never sent', async () => {
    server.noResults = true;
    await expect(SCENARIOS['keyword in a description']!()).rejects.toThrow();
  }, 20000);

  it('catches a limit that is not dropped by Search all photos', async () => {
    useBrowse.setState({ searchAll: () => undefined });
    await expect(SCENARIOS['after a folder was chosen: all photos, then only the folder, then all again']!()).rejects.toThrow();
  }, 20000);

  it('catches a list that shows photos in the wrong order', async () => {
    useBrowse.setState({ setSearchSort: () => undefined });
    await expect(SCENARIOS['sort orders: newest first, oldest first, best match']!()).rejects.toThrow();
  }, 20000);
});
