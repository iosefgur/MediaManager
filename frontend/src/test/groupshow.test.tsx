import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { ApiError } from '../api/errors';
import { useGroupGuard } from '../data/groupGuard';
import { FilterChips, useFilterChips } from '../components/FilterChips';
import { PeoplePanel } from '../components/PeoplePanel';
import { SavedViews } from '../components/SavedViews';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useContextMenu } from '../state/contextMenu';
import { handleEvent, useLive } from '../state/events';
import { beginDecision, endDecision, useGroupCounts } from '../state/faceGroups';
import { useToasts } from '../state/toast';

const people = [{ id: 1, name: 'Sam', cover_face_id: null, confirmed_count: 2, suggested_count: 0, photo_count: 5, revision: 1 }];
const groupPage = (ids: number[], next: string | null) => ({
  data: { items: ids.map((id) => ({ id, face_count: id + 1, photo_count: id * 2, sample_face_ids: [] })), next_cursor: next },
  response: { ok: true },
});

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  get.mockImplementation((path: string) => {
    if (path === '/people') return Promise.resolve({ data: { items: people }, response: { ok: true } });
    if (path === '/people/{id}') return Promise.resolve({ data: people[0], response: { ok: true } });
    if (path === '/face-clusters') return Promise.resolve(groupPage([7, 8], null));
    if (path === '/saved-views') return Promise.resolve({ data: { items: [] }, response: { ok: true } });
    return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
  });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useToasts.setState({ toasts: [] });
  useGroupCounts.setState({ counts: {} });
  useContextMenu.getState().close();
  endDecision();
});

describe('showing a person or a group', () => {
  it('clears the other filters, the set, the search and the view, and keeps the sort', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, set_id: 4, tag_ids: [1] }, sort: 'name_asc', search: 'x', mode: 'similar', similarTo: 9 });
    useBrowse.getState().showGroup(7, 12);
    const s = useBrowse.getState();
    expect(s.filter).toEqual({ versions: 'latest', media_kind: 'image', face_cluster_id: 7 });
    expect([s.sort, s.search, s.mode, s.similarTo]).toEqual(['name_asc', '', 'browse', null]);
    useBrowse.getState().showPerson(3);
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [3] });
  });

  it('turns set_order into taken_desc', () => {
    useBrowse.setState({ sort: 'set_order' });
    useBrowse.getState().showGroup(7);
    expect(useBrowse.getState().sort).toBe('taken_desc');
    useBrowse.setState({ sort: 'set_order' });
    useBrowse.getState().showPerson(1);
    expect(useBrowse.getState().sort).toBe('taken_desc');
  });

  it('adds a removable chip that counts as a filter, with the face count', async () => {
    useBrowse.getState().showGroup(7, 12);
    function Count() {
      return <span data-testid="n">{useFilterChips().length}</span>;
    }
    render(
      <>
        <FilterChips />
        <Count />
      </>,
    );
    expect(screen.getByText('Unnamed group (12 faces)')).toBeInTheDocument();
    expect(screen.getByTestId('n')).toHaveTextContent('1');
    await userEvent.click(screen.getByRole('button', { name: /Unnamed group/ }));
    expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined();
  });

  it('keeps extra filters and the sort working on top of the group', () => {
    useBrowse.getState().showGroup(7, 3);
    useBrowse.getState().patchFilter({ min_rating: 3 });
    useBrowse.getState().setSort('added_desc');
    expect(useBrowse.getState().filter).toMatchObject({ face_cluster_id: 7, min_rating: 3 });
  });
});

describe('a shown group that was replaced', () => {
  function Probe({ error }: { error: unknown }) {
    return <span data-testid="gone">{String(useGroupGuard(error))}</span>;
  }
  const notFound = new ApiError('not_found', 404, 'gone');

  it('drops the group on a 404 and says so once', async () => {
    useBrowse.getState().showGroup(7, 3);
    const { rerender } = render(<Probe error={null} />);
    rerender(<Probe error={notFound} />);
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined());
    rerender(<Probe error={notFound} />);
    expect(useToasts.getState().toasts).toHaveLength(1);
  });

  it('drops the group when the groups changed, but not for other 404s', async () => {
    useBrowse.getState().showGroup(7, 3);
    render(<Probe error={null} />);
    act(() => handleEvent({ type: 'face_clusters.changed', data: {} } as never));
    await waitFor(() => expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined());
    expect(useToasts.getState().toasts).toHaveLength(1);
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, set_id: 2 } });
    render(<Probe error={notFound} />);
    expect(useBrowse.getState().filter.set_id).toBe(2);
  });

  it('does nothing while the group is being named', () => {
    useBrowse.getState().showGroup(7, 3);
    render(<Probe error={null} />);
    beginDecision(7);
    act(() => handleEvent({ type: 'face_clusters.changed', data: {} } as never));
    expect(useBrowse.getState().filter.face_cluster_id).toBe(7);
    expect(useLive.getState().groupsReplaced).toBeGreaterThan(0);
  });
});

describe('people panel', () => {
  it('shows a group from its context menu (keyboard) and marks it', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    const cards = await screen.findAllByTestId('group-card');
    cards[0]!.focus();
    await userEvent.keyboard('{ContextMenu}');
    const items = useContextMenu.getState().items;
    expect(items.map((i) => i.label)).toEqual(['Show photos (14)', 'Open']);
    act(() => items[0]!.onSelect!());
    expect(useBrowse.getState().filter.face_cluster_id).toBe(7);
    expect(useGroupCounts.getState().counts[7]).toBe(8);
    await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveAttribute('data-shown', 'true'));
    expect(screen.getAllByTestId('group-card')[1]).not.toHaveAttribute('aria-current');
  });

  it('has a Show photos button in an opened group', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click((await screen.findAllByTestId('group-card'))[1]!);
    await userEvent.click(await screen.findByTestId('group-show'));
    expect(useBrowse.getState().filter.face_cluster_id).toBe(8);
    expect(screen.getByTestId('group-detail')).toBeInTheDocument();
  });

  it('shows a person from the row menu and the detail button', async () => {
    render(<PeoplePanel />);
    const row = await screen.findByTestId('person-row');
    row.focus();
    await userEvent.keyboard('{Shift>}{F10}{/Shift}');
    act(() => useContextMenu.getState().items[0]!.onSelect!());
    expect(useBrowse.getState().filter.person_ids).toEqual([1]);
    await waitFor(() => expect(screen.getByTestId('person-row')).toHaveAttribute('data-shown', 'true'));
    useBrowse.getState().showAll();
    await userEvent.click(screen.getByTestId('person-row'));
    await userEvent.click(await screen.findByTestId('person-show'));
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [1] });
  });

  it('loads more groups with the cursor and starts over if the groups were replaced', async () => {
    get.mockImplementation((path: string, opts: { params?: { query?: { cursor?: string } } }) => {
      if (path !== '/face-clusters') return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
      return Promise.resolve(opts.params?.query?.cursor === 'c1' ? groupPage([9], null) : groupPage([7, 8], 'c1'));
    });
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    expect(await screen.findAllByTestId('group-card')).toHaveLength(2);
    await userEvent.click(screen.getByTestId('groups-more'));
    expect(await screen.findAllByTestId('group-card')).toHaveLength(3);
    expect(screen.queryByTestId('groups-more')).toBeNull();
    const call = get.mock.calls.find((c) => c[1]?.params?.query?.cursor === 'c1')!;
    expect(call[1].params.query.limit).toBe(50);
  });

  it('loads the last groups in big pages, keeps the order, focuses the last one and can go back to the first', async () => {
    get.mockImplementation((path: string, opts: { params?: { query?: { cursor?: string; limit?: number } } }) => {
      if (path !== '/face-clusters') return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
      const c = opts.params?.query?.cursor;
      return Promise.resolve(c === 'c1' ? groupPage([9, 10], 'c2') : c === 'c2' ? groupPage([11], null) : groupPage([7, 8], 'c1'));
    });
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    await userEvent.click(screen.getByTestId('groups-last'));
    await waitFor(() => expect(screen.getAllByTestId('group-card')).toHaveLength(5));
    expect(screen.getAllByTestId('group-card').map((c) => c.getAttribute('data-cluster-id'))).toEqual(['7', '8', '9', '10', '11']);
    expect(get.mock.calls.filter((c) => c[1]?.params?.query?.cursor).every((c) => c[1].params.query.limit === 500)).toBe(true);
    await waitFor(() => expect(screen.getAllByTestId('group-card')[4]).toHaveFocus());
    expect(screen.queryByTestId('groups-more')).toBeNull();
    expect(screen.queryByTestId('groups-last')).toBeNull();
    await userEvent.click(screen.getByTestId('groups-first'));
    await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveFocus());
  });

  it('starts over once if the groups were rebuilt while loading, then stops with a message', async () => {
    let calls = 0;
    get.mockImplementation((path: string, opts: { params?: { query?: { cursor?: string } } }) => {
      if (path !== '/face-clusters') return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
      if (!opts.params?.query?.cursor) return Promise.resolve(calls++ === 0 ? groupPage([7], 'c1') : groupPage([20, 21], 'c9'));
      return Promise.reject(new ApiError('not_found', 404, 'gone'));
    });
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    await userEvent.click(screen.getByTestId('groups-last'));
    await waitFor(() => expect(useToasts.getState().toasts).toHaveLength(1));
    expect(screen.getAllByTestId('group-card').map((c) => c.getAttribute('data-cluster-id'))).toEqual(['20', '21']);
    expect(screen.getByTestId('groups-more')).not.toBeDisabled();
  });

  it('shows progress while loading and keeps what was loaded when stopped', async () => {
    get.mockImplementation((path: string, opts: { params?: { query?: { cursor?: string } }; signal?: AbortSignal }) => {
      if (path !== '/face-clusters') return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
      if (!opts.params?.query?.cursor) return Promise.resolve(groupPage([7, 8], 'c1'));
      return new Promise((_r, reject) => opts.signal?.addEventListener('abort', () => reject(new DOMException('x', 'AbortError'))));
    });
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    await userEvent.click(screen.getByTestId('groups-last'));
    expect(await screen.findByTestId('groups-progress')).toHaveTextContent('Loading groups… 2');
    await userEvent.click(screen.getByTestId('groups-stop'));
    await waitFor(() => expect(screen.queryByTestId('groups-progress')).toBeNull());
    expect(screen.getAllByTestId('group-card')).toHaveLength(2);
    expect(screen.getByTestId('groups-last')).not.toBeDisabled();
  });

  it('goes to the person after naming the shown group, and leaves the view when it is ignored', async () => {
    post.mockResolvedValue({ data: {}, response: { ok: true } });
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click((await screen.findAllByTestId('group-card'))[0]!);
    useBrowse.getState().showGroup(7, 8);
    await userEvent.click(await screen.findByTestId('group-name'));
    await userEvent.click(await screen.findByTestId('picker-person'));
    await waitFor(() => expect(useBrowse.getState().filter.person_ids).toEqual([1]));
    expect(useBrowse.getState().filter.face_cluster_id).toBeUndefined();
    expect(useToasts.getState().toasts).toHaveLength(0);

    await userEvent.click((await screen.findAllByTestId('group-card'))[0]!);
    useBrowse.getState().showGroup(7, 8);
    await userEvent.click(await screen.findByTestId('group-ignore'));
    await userEvent.click(await screen.findByTestId('group-ignore-confirm'));
    await waitFor(() => expect(useBrowse.getState().filter).toEqual({ versions: 'latest', media_kind: 'image' }));
  });
});

describe('saved views', () => {
  it('cannot be saved while a group is shown, with a reason', async () => {
    useBrowse.getState().showGroup(7, 3);
    render(<SavedViews />);
    const btn = screen.getByRole('button', { name: /Save this view/ });
    expect(btn).toBeDisabled();
    expect(screen.getByTestId('save-view-group-help')).toHaveTextContent(/cannot be saved/);
    useBrowse.getState().showAll();
    await waitFor(() => expect(screen.getByRole('button', { name: /Save this view/ })).toBeEnabled());
  });
});
