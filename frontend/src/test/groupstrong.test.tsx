import { render, screen, within } from '@testing-library/react';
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

import { PeoplePanel } from '../components/PeoplePanel';
import { DEFAULT_FILTER } from '../lib/filter';
import { STRONG_MATCH_SCORE, strongMatches } from '../lib/groupBulk';
import { useBrowse } from '../state/browse';
import { endDecision } from '../state/faceGroups';
import { useToasts } from '../state/toast';

type Sug = { person_id: number; person_name: string; score: number } | null;
const sug = (id: number, name: string, score: number): Sug => ({ person_id: id, person_name: name, score });
const group = (id: number, suggestion: Sug = null, faces = 4) => ({ id, face_count: faces, photo_count: 3, sample_face_ids: [], suggestion });
const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });

let list: ReturnType<typeof group>[];

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  localStorage.clear();
  // Sorted like the server: suggested first, best score first.
  list = [group(1, sug(5, 'Dana', 0.95)), group(2, sug(6, 'Omer', 0.75), 3), group(3, sug(5, 'Dana', 0.74)), group(4), group(5)];
  get.mockImplementation((path: string) => {
    if (path === '/face-clusters') return ok({ items: list, next_cursor: null });
    return ok({ items: [], next_cursor: null });
  });
  post.mockImplementation(() => ok({ matched: 1, changed: 1, skipped: 0 }));
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useToasts.setState({ toasts: [] });
  endDecision();
});

async function openGroups() {
  render(<PeoplePanel />);
  await userEvent.click(screen.getByTestId('people-view-groups'));
  await screen.findAllByTestId('group-card');
}

describe('strongMatches', () => {
  it('keeps the leading suggested groups at or above the threshold (0.75)', () => {
    expect(STRONG_MATCH_SCORE).toBe(0.75);
    expect(strongMatches(list).map((g) => g.id)).toEqual([1, 2]);
    expect(strongMatches([group(1, sug(5, 'A', 0.5))])).toEqual([]);
  });
});

describe('groups list headings', () => {
  it('has one heading above the suggested groups with their count and one above the rest', async () => {
    await openGroups();
    const heads = screen.getAllByTestId('group-heading');
    expect(heads.map((h) => h.textContent)).toEqual(['Suggested names (3)', 'Unnamed groups']);
    const cards = screen.getAllByTestId('group-card');
    expect(heads[0]!.closest('li')).toBe(cards[0]!.closest('li'));
    expect(heads[1]!.closest('li')).toBe(cards[3]!.closest('li'));
  });
  it('uses suggested_total from the first page, and keeps it after loading more pages', async () => {
    get.mockImplementation((path: string, opts?: { params?: { query?: { cursor?: string } } }) => {
      if (path !== '/face-clusters') return ok({ items: [], next_cursor: null });
      if (opts?.params?.query?.cursor) return ok({ items: [group(6, sug(5, 'Dana', 0.5)), group(7)], next_cursor: null });
      return ok({ items: list, next_cursor: 'c1', suggested_total: 120 });
    });
    await openGroups();
    expect(screen.getAllByTestId('group-heading')[0]!.textContent).toBe('Suggested names (120)');
    await userEvent.click(await screen.findByTestId('groups-more'));
    await vi.waitFor(() => expect(screen.getAllByTestId('group-card').length).toBeGreaterThan(5));
    expect(screen.getAllByTestId('group-heading')[0]!.textContent).toBe('Suggested names (120)');
  });
  it('has no headings when no group has a suggestion', async () => {
    list = [group(4), group(5)];
    await openGroups();
    expect(screen.queryByTestId('group-heading')).toBeNull();
  });
});

describe('Accept strong matches', () => {
  it('selects the strong groups and shows the summary; nothing is named before the confirm button', async () => {
    await openGroups();
    await userEvent.click(screen.getByTestId('groups-accept-strong'));
    const lines = await screen.findByTestId('groups-confirm-lines');
    expect(within(lines).getAllByRole('listitem')).toHaveLength(2);
    expect(screen.getByTestId('groups-confirm-total').textContent).toMatch(/2 groups/);
    expect(screen.getByTestId('groups-selected-count').textContent).toBe('2 selected');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('groups-confirm-cancel'));
    expect(post).not.toHaveBeenCalled();
  });
  it('names the selected groups only after the confirm button', async () => {
    await openGroups();
    await userEvent.click(screen.getByTestId('groups-accept-strong'));
    await screen.findByTestId('groups-confirm-lines');
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    const ids = post.mock.calls.map((c) => (c[1] as { params: { path: { id: number } } }).params.path.id).sort();
    expect(ids).toEqual([1, 2]);
  });
  it('says so when no suggestion is strong', async () => {
    list = [group(1, sug(5, 'Dana', 0.6)), group(2)];
    await openGroups();
    await userEvent.click(screen.getByTestId('groups-accept-strong'));
    expect(await screen.findByTestId('groups-message')).toHaveTextContent('No suggested group is a strong match.');
    expect(screen.queryByTestId('groups-confirm-lines')).toBeNull();
    expect(post).not.toHaveBeenCalled();
  });
});
