import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { FilterBar } from '../components/FilterBar';
import { FilterChips, useFilterChips } from '../components/FilterChips';
import { PeoplePanel } from '../components/PeoplePanel';
import { personNames } from '../data/personNames';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';

const people = [
  { id: 1, name: 'דנה', cover_face_id: null, confirmed_count: 4, suggested_count: 0, revision: 1 },
  { id: 2, name: 'Sam', cover_face_id: null, confirmed_count: 2, suggested_count: 1, revision: 1 },
];

beforeEach(() => {
  get.mockReset();
  get.mockImplementation((path: string, opts: { params?: { path?: { id?: number } } }) => {
    if (path === '/people') return Promise.resolve({ data: { items: people }, response: { ok: true } });
    if (path === '/people/{id}') return Promise.resolve({ data: people.find((p) => p.id === opts.params?.path?.id), response: { ok: true } });
    return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
  });
  personNames.clear();
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
});

describe('people panel selection', () => {
  it('marks the selected view button', async () => {
    render(<PeoplePanel />);
    expect(screen.getByTestId('people-view-people')).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByTestId('people-view-groups'));
    expect(screen.getByTestId('people-view-groups')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('people-view-people')).toHaveAttribute('aria-pressed', 'false');
  });

  it('keeps the person that was opened highlighted when going back', async () => {
    render(<PeoplePanel />);
    const rows = await screen.findAllByTestId('person-row');
    expect(rows.every((r) => !r.hasAttribute('aria-current'))).toBe(true);
    await userEvent.click(rows[1]!);
    await screen.findByTestId('person-detail');
    await userEvent.click(screen.getByRole('button', { name: /Back/ }));
    const again = await screen.findAllByTestId('person-row');
    expect(again[1]).toHaveAttribute('aria-current', 'true');
    expect(again[1]).toHaveClass('current');
    expect(again[0]).not.toHaveAttribute('aria-current');
  });

  it('keeps the group that was opened highlighted when going back', async () => {
    get.mockImplementation((path: string) =>
      Promise.resolve({ data: path === '/face-clusters' ? { items: [{ id: 7, face_count: 3, sample_face_ids: [] }, { id: 8, face_count: 2, sample_face_ids: [] }] } : { items: [], next_cursor: null }, response: { ok: true } }),
    );
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    const cards = await screen.findAllByTestId('group-card');
    await userEvent.click(cards[1]!);
    await screen.findByRole('button', { name: /Back/i });
    await userEvent.click(screen.getByRole('button', { name: /Back/i }));
    const again = await screen.findAllByTestId('group-card');
    expect(again[1]).toHaveAttribute('aria-current', 'true');
    expect(again[0]).not.toHaveAttribute('aria-current');
  });
});

describe('person filter chips', () => {
  it('shows one chip per person with the name and a remove button', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [1, 2] } });
    render(<FilterChips />);
    const list = await screen.findByTestId('filter-chips');
    await waitFor(() => expect(within(list).getByText('דנה')).toBeInTheDocument());
    expect(within(list).getByText('Sam')).toBeInTheDocument();
    await userEvent.click(within(list).getByRole('button', { name: 'Remove Sam from the filter' }));
    expect(useBrowse.getState().filter.person_ids).toEqual([1]);
    await userEvent.click(within(list).getByRole('button', { name: 'Remove דנה from the filter' }));
    expect(useBrowse.getState().filter.person_ids).toBeUndefined();
  });

  it('uses a neutral name when the person is unknown', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [99] } });
    render(<FilterChips />);
    expect(await screen.findByText('Person')).toBeInTheDocument();
  });

  it('counts for the toolbar badge', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [1] } });
    let n = 0;
    function Probe() {
      n = useFilterChips().length;
      return null;
    }
    render(<Probe />);
    expect(n).toBe(1);
  });
});

describe('filter bar shows what differs from the default', () => {
  const label = (text: string) => screen.getByText(text).closest('label')!;

  it('has no accent when everything is default', () => {
    render(<FilterBar />);
    expect(document.querySelectorAll('.set')).toHaveLength(0);
  });

  it('marks dates, camera, rating, GPS, sort, checked boxes and tags', () => {
    useBrowse.setState({
      filter: { ...DEFAULT_FILTER, taken_from: '2020-01-01', camera_model: 'X', min_rating: 3, has_location: false, favourite: true, unreadable: true, tag_ids: [5] },
      sort: 'name_asc',
    });
    render(<FilterBar />);
    for (const name of ['From', 'Camera model', 'Rating at least', 'Location', 'Sort', 'Favourites only', 'Unreadable photos']) {
      expect(label(name), name).toHaveClass('set');
    }
    expect(label('To')).not.toHaveClass('set');
    expect(label('Undated only')).not.toHaveClass('set');
    expect(document.querySelector('.tag-filter')).toHaveClass('set');
  });
});
