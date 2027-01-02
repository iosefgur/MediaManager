import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type Body = { filter: { person_ids?: number[]; favourite?: boolean }; sort: string; cursor?: string; start?: Record<string, unknown>; limit: number };
const post = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({ ...(await orig<object>()), api: { POST: post, GET: get, PUT: vi.fn() } }));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));

import type { AssetSummary } from '../api/types';
import { Library } from '../components/Library';
import { plain } from '../lib/peopleText';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useContextMenu } from '../state/contextMenu';
import { listApi, useReveal } from '../state/listNav';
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
  return Array.from({ length: TOTAL }, (_, i) => i + 1).filter((id) => (!filter.person_ids || id % 7 === 0) && (!filter.favourite || id % 10 === 0));
}

let queries: Body[] = [];
let oldServer = false;
/** Pages before the first are never answered, so the window keeps a gap above it. */
let holdPrev = false;
function server(path: string, opts: { body: Body }) {
  if (path === '/assets/timeline') return ok({ buckets: [{ period: '2024-01', count: 600 }, { period: '2023-05', count: 395 }], undated_count: 5 });
  if (path !== '/assets/query') return ok({ items: [] });
  const b = opts.body;
  queries.push(b);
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

describe('the library list', () => {
  it('shows the number of photos from the timeline, once, in the title bar only', async () => {
    render(<Library />);
    await waitFor(() => expect(screen.getByTestId('library-count')).toHaveTextContent('1,000 photos'));
    expect(screen.getAllByTestId('library-count')).toHaveLength(1);
    expect(screen.getByTestId('library-toolbar')).not.toHaveTextContent('photos');
    expect(queries[0]!.start).toBeUndefined();
  });

  it('goes to the real end and back to the real top, selecting the photo there', async () => {
    holdPrev = true;
    render(<Library />);
    await settled(1);
    await waitFor(() => expect(listApi.current).not.toBeNull());
    await act(async () => listApi.current!.end());
    await waitFor(() => expect(selected()).toEqual([1000]));
    expect(queries.some((q) => (q.start as { at?: string } | undefined)?.at === 'end')).toBe(true);
    await act(async () => listApi.current!.top());
    await waitFor(() => expect(selected()).toEqual([1]));
    // The top is read again from the start of the list, with neither a start nor a cursor.
    expect(queries.filter((q) => !q.start && !q.cursor).length).toBe(2);
  });

  it('jumps to a year with start.period without filtering', async () => {
    render(<Library />);
    await settled(1);
    await waitFor(() => expect(screen.getByTestId('date-strip')).toBeInTheDocument());
    const before = useBrowse.getState().filter;
    await act(async () => screen.getByRole('button', { name: /Jump to 2023/ }).click());
    await waitFor(() => expect(queries.some((q) => (q.start as { period?: string } | undefined)?.period === '2023')).toBe(true));
    await waitFor(() => expect(selected()).toEqual([601]));
    expect(useBrowse.getState().filter).toEqual(before);
    await act(async () => screen.getByRole('button', { name: /Photos without a date/ }).click());
    await waitFor(() => expect(queries.some((q) => (q.start as { at?: string } | undefined)?.at === 'undated')).toBe(true));
  });

  it('keeps the selected photo and the keyboard cursor on it when earlier photos are added above', async () => {
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(555, { all: true }));
    await waitFor(() => expect(selected()).toEqual([555]));
    expect(queries.some((q) => (q.start as { asset_id?: number } | undefined)?.asset_id === 555)).toBe(true);
    // The pages above are read; the cursor stays on photo 555, which is now at index 554.
    await waitFor(() => expect(useSelection.getState().cursor).toBe(554));
    expect(selected()).toEqual([555]);
  });

  it('shows no date strip outside date-sorted lists', async () => {
    useBrowse.setState({ sort: 'name_asc' });
    render(<Library />);
    await settled(1);
    expect(screen.queryByTestId('date-strip')).toBeNull();
  });

  it('fails clearly, without hanging, when the server cannot page both ways', async () => {
    oldServer = true;
    render(<Library />);
    const box = await screen.findByRole('alert');
    expect(box).toHaveTextContent(/older than this app/);
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});

describe('the same menu in every view', () => {
  const menu = () => useContextMenu.getState().items;
  it('offers sort in a browsed list and top, end and all photos', async () => {
    render(<Library />);
    await settled(1);
    fireEvent.contextMenu(screen.getByTestId('grid'));
    const sort = menu().find((i) => i.id === 'g-sort')!;
    expect(sort.disabled).toBe(false);
    expect(sort.submenu!.map((i) => i.label)).toEqual(['Newest first', 'Oldest first', 'Recently added', 'File name']);
    expect(sort.submenu![0]!.checked).toBe(true);
    expect(menu().map((i) => i.id)).toEqual(expect.arrayContaining(['g-top', 'g-end', 'g-allphotos']));
  });

  it('offers newest, oldest and best match in search results', async () => {
    post.mockImplementation((path: string, opts: { body: Body }) => (path === '/search' ? ok({ items: [{ asset: item(1) }], semantic_status: 'used' }) : server(path, opts)));
    act(() => useBrowse.getState().setSearch('beach'));
    render(<Library />);
    await waitFor(() => expect(screen.getByTestId('library-count')).toHaveTextContent('1 photo'));
    fireEvent.contextMenu(screen.getByTestId('grid'));
    const sort = menu().find((i) => i.id === 'g-sort')!;
    expect(sort.disabled).toBeFalsy();
    expect(sort.submenu!.map((i) => i.label)).toEqual(['Newest first', 'Oldest first', 'Best match']);
    expect(sort.submenu![0]!.checked).toBe(true);
    expect(menu().map((i) => i.id)).toEqual(expect.arrayContaining(['g-top', 'g-end', 'g-allphotos', 'g-justified']));
  });
});

describe('an empty list of several people', () => {
  it('says they are never together, unless another filter could be the cause', async () => {
    post.mockImplementation((path: string) => (path === '/assets/query' ? ok({ items: [], next_cursor: null, prev_cursor: null }) : ok({ items: [], buckets: [], undated_count: 0 })));
    get.mockImplementation(() => ok({ items: [{ id: 1, name: 'Anna' }, { id: 2, name: 'Ben' }] }));
    act(() => useBrowse.getState().showPeople([1, 2]));
    render(<Library />);
    await waitFor(() => expect(screen.getByText(/No photo shows .* together/)).toBeInTheDocument());
    act(() => useBrowse.getState().patchFilter({ favourite: true }));
    await waitFor(() => expect(screen.getByText('No photos match.')).toBeInTheDocument());
  });
});

describe('the empty words follow the kind of list', () => {
  it('videos only says videos, photos + videos says both, photos only keeps photos', async () => {
    post.mockImplementation((path: string) => (path === '/assets/query' ? ok({ items: [], next_cursor: null, prev_cursor: null }) : ok({ items: [], buckets: [], undated_count: 0 })));
    get.mockImplementation(() => ok({ items: [{ id: 1, name: 'Anna' }, { id: 2, name: 'Ben' }] }));
    act(() => useBrowse.getState().showPeople([1, 2]));
    render(<Library />);
    await waitFor(() => expect(screen.getByText(/No photo shows .* together/)).toBeInTheDocument());
    act(() => useBrowse.getState().patchFilter({ media_kind: 'video' }));
    await waitFor(() => expect(screen.getByText(/No video shows .* together/)).toBeInTheDocument());
    act(() => useBrowse.getState().patchFilter({ media_kind: 'all' }));
    await waitFor(() => expect(screen.getByText(/No photo or video shows .* together/)).toBeInTheDocument());
    act(() => useBrowse.getState().patchFilter({ favourite: true }));
    await waitFor(() => expect(screen.getByText('No photos or videos match.')).toBeInTheDocument());
    act(() => useBrowse.getState().patchFilter({ media_kind: 'video' }));
    await waitFor(() => expect(screen.getByText('No videos match.')).toBeInTheDocument());
  });
});

describe('a face leads to its photo', () => {
  it('shows the person first when they are not shown, then selects the photo', async () => {
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(70, { person: 5 }));
    await waitFor(() => expect(useBrowse.getState().filter.person_ids).toEqual([5]));
    await waitFor(() => expect(selected()).toEqual([70]));
    expect(useReveal.getState().request).toBeNull();
  });

  it('leaves the other filters alone when the person is shown and the photo is in the list', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [5], favourite: true } });
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(140, { person: 5 }));
    await waitFor(() => expect(selected()).toEqual([140]));
    expect(useBrowse.getState().filter.favourite).toBe(true);
  });

  it('clears the extra filters only when they hide the photo', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [5], favourite: true } });
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(77, { person: 5 }));
    await waitFor(() => expect(selected()).toEqual([77]));
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [5] });
  });

  it('says so only when the server does not know the photo', async () => {
    get.mockImplementation(() => fail(404, 'not_found'));
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [5] } });
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(5000, { person: 5 }));
    await waitFor(() => expect(useToasts.getState().toasts.length).toBe(1));
    expect(useToasts.getState().toasts[0]!.text).toMatch(/cannot be shown/);
    expect(useReveal.getState().request).toBeNull();
    expect(selected()).toEqual([]);
  });

  it('opens the photo in the viewer when asked to', async () => {
    render(<Library />);
    await settled(1);
    act(() => useReveal.getState().reveal(3, { all: true }, true));
    await waitFor(() => expect(useNav.getState().viewerId).toBe(3));
  });

  it('leaves a search, similar or duplicates view for the plain list when the faces are of all photos', async () => {
    act(() => useBrowse.getState().setSearch('beach'));
    post.mockImplementation((path: string, opts: { body: Body }) => (path === '/search' ? ok({ items: [], semantic_status: 'used' }) : server(path, opts)));
    render(<Library />);
    await waitFor(() => expect(screen.getByTestId('grid')).toBeInTheDocument());
    act(() => useReveal.getState().reveal(12, { all: true }));
    await waitFor(() => expect(selected()).toEqual([12]));
    expect(useBrowse.getState().search).toBe('');
  });
});

describe('searches shown like a folder', () => {
  const named = (text: string, id: number, name: string) => ({ text, persons: [{ id, name }], person_count: 1 });
  const searchBodies: Record<string, unknown>[] = [];
  function answer(extra: Record<string, unknown>) {
    searchBodies.length = 0;
    post.mockImplementation((path: string, opts: { body: Body & Record<string, unknown> }) => {
      if (path !== '/search') return server(path, opts);
      searchBodies.push(opts.body);
      return ok({ items: [], total: 0, total_is_minimum: false, weak_count: 0, semantic_status: 'used', people: [], other_words: opts.body['query'], ...extra });
    });
  }

  it('videos only: the words say videos, and the probable videos are offered and opened as guesses', async () => {
    answer({ semantic_status: 'not_needed', people: [named('dana', 5, 'Dana'), named('omer', 6, 'Omer')], other_words: '' });
    const inner = post.getMockImplementation()!;
    post.mockImplementation((path: string, opts: { body: { filter: { media_kind?: string; include_probable_videos?: boolean } } }) => {
      if (path === '/assets/timeline' && opts.body.filter.media_kind === 'video') return ok({ buckets: opts.body.filter.include_probable_videos ? [{ period: '2024-01', count: 4 }] : [], undated_count: 0 });
      if (path === '/assets/query' && opts.body.filter.media_kind === 'video') return ok({ items: [], next_cursor: null, prev_cursor: null });
      return inner(path, opts as never);
    });
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, media_kind: 'video' } });
    act(() => useBrowse.getState().setSearch('Dana and Omer'));
    render(<Library />);
    await waitFor(() => expect(screen.getByTestId('search-probable-link')).toBeInTheDocument());
    expect(plain(screen.getByTestId('search-read').textContent ?? '')).toContain('Videos showing Dana and Omer: 0 videos');
    expect(screen.getByTestId('search-probable-videos').textContent).toContain('No video has');
    expect(screen.getByTestId('search-probable-link').textContent).toContain('4 probable videos');
    act(() => screen.getByTestId('search-probable-link').click());
    const f = useBrowse.getState().filter;
    expect(f.person_ids).toEqual([5, 6]);
    expect(f.include_probable_videos).toBe(true);
    expect(f.media_kind).toBe('video');
    expect(useBrowse.getState().search).toBe('');
  });

  it('lists names only through the normal list with person_any, and counts from the timeline', async () => {
    answer({ semantic_status: 'not_needed', people: [named('dana', 5, 'Dana'), named('omer', 6, 'Omer')], other_words: '' });
    act(() => useBrowse.getState().setSearch('Dana and Omer'));
    render(<Library />);
    await waitFor(() => expect(queries.length).toBeGreaterThan(0));
    expect(searchBodies).toHaveLength(1);
    expect(searchBodies[0]).toMatchObject({ limit: 1 });
    expect((queries[0]!.filter as Record<string, unknown>)['person_any']).toEqual([[5], [6]]);
    expect(queries[0]!.limit).toBe(200);
    await waitFor(() => expect(plain(screen.getByTestId('search-read').textContent ?? '')).toContain('Photos showing Dana and Omer: 1,000 photos'));
  });

  it('shows loading, not an empty list, while the names are read', async () => {
    post.mockImplementation((path: string, opts: { body: Body }) => (path === '/search' ? new Promise(() => undefined) : server(path, opts)));
    act(() => useBrowse.getState().setSearch('Dana'));
    render(<Library />);
    await waitFor(() => expect(screen.getByTestId('grid')).toBeInTheDocument());
    expect(screen.queryByText('No photos match.')).toBeNull();
    expect(queries).toHaveLength(0);
  });

  it('asks for 500 newest first for other searches and counts from the total', async () => {
    answer({ items: [{ asset: item(1), matched: ['tag'] }], total: 1200, total_is_minimum: true, weak_count: 4, people: [named('omer', 6, 'Omer')], other_words: 'snow' });
    act(() => useBrowse.getState().setSearch('Omer snow'));
    render(<Library />);
    await waitFor(() => expect(searchBodies.length).toBe(2));
    expect(searchBodies[1]).toMatchObject({ limit: 500, sort: 'taken_desc' });
    expect(searchBodies[1]!['include_weak']).toBeUndefined();
    await waitFor(() => expect(screen.getByTestId('library-count')).toHaveTextContent('Best 1 of 1,200+'));
    expect(queries).toHaveLength(0);
    expect(screen.queryByTestId('search-weak')).toBeNull();
  });

  it('offers weaker matches only while the strong ones fit, and a way back', async () => {
    answer({ items: [{ asset: item(1), matched: ['tag'] }], total: 3, weak_count: 4 });
    act(() => useBrowse.getState().setSearch('beach'));
    render(<Library />);
    await userEvent.click(await screen.findByTestId('search-weak'));
    await waitFor(() => expect(searchBodies.at(-1)).toMatchObject({ include_weak: true }));
    expect(await screen.findByTestId('search-weak-off')).toBeInTheDocument();
  });

  it('says nothing is strong and offers the weaker matches', async () => {
    answer({ total: 0, weak_count: 7 });
    act(() => useBrowse.getState().setSearch('beach'));
    render(<Library />);
    expect(await screen.findByTestId('search-no-strong')).toBeInTheDocument();
    expect(screen.getByTestId('search-weak')).toHaveTextContent('Show 7 weaker matches');
  });
});
