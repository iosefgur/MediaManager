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

import { FilterChips } from '../components/FilterChips';
import { FolderTitle } from '../components/FolderTitle';
import { PeoplePanel } from '../components/PeoplePanel';
import { SearchReading } from '../components/SearchReading';
import { personNames } from '../data/personNames';
import { searchPage, type SearchInfo } from '../data/queries';
import { DEFAULT_FILTER } from '../lib/filter';
import { joinNames, plain, remainingQuery } from '../lib/peopleText';
import { useBrowse } from '../state/browse';
import { scopeShown } from '../state/listNav';

const person = (id: number, name: string) => ({ id, name, cover_face_id: null, confirmed_count: 2, suggested_count: 0, photo_count: 5, revision: 1 });
const people = [person(1, 'Anna'), person(2, 'Ben'), person(3, 'אורי'), person(4, 'Carl')];

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  get.mockImplementation((path: string) => Promise.resolve({ data: path === '/people' ? { items: people } : { items: [] }, response: { ok: true } }));
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  personNames.clear();
  people.forEach((p) => personNames.set(p.id, p.name));
});

const info = (over: Partial<SearchInfo>): SearchInfo => ({ query: 'q', status: 'used', reads: true, people: [], otherWords: '', count: 3, total: 3, totalIsMinimum: false, weakCount: 0, limit: 500, ...over });
const named = (text: string, ...names: [number, string][]) => ({ text, persons: names.map(([id, name]) => ({ id, name })), personCount: names.length });

describe('how a search was read', () => {
  it('lists the names and the other words, with no meaning message when only names were given', () => {
    render(<SearchReading search="q" info={info({ status: 'not_needed', people: [named('anna', [1, 'Anna']), named('ben', [2, 'Ben'])] })} />);
    expect(plain(screen.getByTestId('search-read').textContent ?? '')).toContain('Photos showing Anna and Ben');
    expect(screen.queryByTestId('search-semantic')).toBeNull();
    expect(screen.queryByTestId('search-never-together')).toBeNull();
  });

  it('adds the other words, and with the worker off speaks only about them', () => {
    render(<SearchReading search="q" info={info({ status: 'worker_offline', people: [named('anna', [1, 'Anna'])], otherWords: 'beach' })} />);
    expect(plain(screen.getByTestId('search-read').textContent ?? '')).toContain('Photos showing Anna, matching “beach”');
    const m = screen.getByTestId('search-semantic').textContent!;
    expect(m).toContain('“beach”');
    expect(m).not.toMatch(/meaning search is unavailable/);
  });

  it('says nothing about the worker when names were found and no other words are left', () => {
    render(<SearchReading search="q" info={info({ status: 'worker_offline', people: [named('anna', [1, 'Anna'])] })} />);
    expect(screen.queryByTestId('search-semantic')).toBeNull();
  });

  it('keeps the old messages without names, and ignores an old answer', () => {
    const { rerender } = render(<SearchReading search="q" info={info({ status: 'worker_offline', otherWords: 'q' })} />);
    expect(plain(screen.getByTestId('search-semantic').textContent ?? '')).toContain('unavailable while the AI worker is off');
    rerender(<SearchReading search="other" info={info({ status: 'worker_offline' })} />);
    expect(screen.queryByTestId('search-reading')).toBeNull();
    rerender(<SearchReading search="q" info={info({ status: 'used' })} />);
    expect(screen.queryByTestId('search-reading')).toBeNull();
  });

  it('says clearly when the people are never together', () => {
    render(<SearchReading search="q" info={info({ status: 'not_needed', count: 0, people: [named('anna', [1, 'Anna']), named('ben', [2, 'Ben'])] })} />);
    expect(plain(screen.getByTestId('search-never-together').textContent ?? '')).toContain('No photo shows Anna and Ben together.');
  });

  it('does not claim "never together" when the other words could not be searched by meaning', () => {
    render(<SearchReading search="q" info={info({ status: 'worker_offline', count: 0, otherWords: 'beach', people: [named('anna', [1, 'Anna']), named('ben', [2, 'Ben'])] })} />);
    expect(screen.queryByTestId('search-never-together')).toBeNull();
  });

  it('shows a name that fits several people and lets the user pick one', async () => {
    useBrowse.setState({ search: 'q' });
    const i = info({ status: 'not_needed', people: [named('omer', [5, 'Omer A'], [6, 'Omer B']), named('anna', [1, 'Anna'])], otherWords: 'beach' });
    render(<SearchReading search="q" info={i} />);
    expect(plain(screen.getByTestId('search-ambiguous').textContent ?? '')).toContain('omer: 2 people');
    await userEvent.click(screen.getAllByTestId('search-pick')[1]!);
    expect(useBrowse.getState().filter.person_ids).toEqual([6]);
    expect(useBrowse.getState().search).toBe('anna, beach');
  });

  it('names the picked person in the reading as well', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, person_ids: [1] }, search: 'q', picked: [1] });
    render(<SearchReading search="q" info={info({ status: 'not_needed', people: [named('ben', [2, 'Ben'])] })} />);
    expect(plain(screen.getByTestId('search-read').textContent ?? '')).toContain('Photos showing Anna and Ben');
  });

  it('picking the only unclear name leaves no search, only the person filter', async () => {
    useBrowse.setState({ search: 'q' });
    render(<SearchReading search="q" info={info({ status: 'not_needed', people: [named('omer', [5, 'Omer A'], [6, 'Omer B'])] })} />);
    await userEvent.click(screen.getAllByTestId('search-pick')[0]!);
    expect(useBrowse.getState().search).toBe('');
    expect(useBrowse.getState().filter.person_ids).toEqual([5]);
  });

  it('reads the new fields and survives an older server', async () => {
    post.mockResolvedValueOnce({ data: { items: [{ asset: { id: 1 } }], semantic_status: 'not_needed', people: [{ text: 'anna', persons: [{ id: 1, name: 'Anna' }], person_count: 1 }], other_words: '' }, response: { ok: true } });
    post.mockResolvedValueOnce({ data: { items: [], semantic_status: 'timeout' }, response: { ok: true } });
    const seen: SearchInfo[] = [];
    await searchPage('Anna', DEFAULT_FILTER, 'best', false, (x: SearchInfo) => seen.push(x))(null, new AbortController().signal);
    await searchPage('beach', DEFAULT_FILTER, 'best', false, (x: SearchInfo) => seen.push(x))(null, new AbortController().signal);
    expect(seen[0]).toMatchObject({ status: 'not_needed', reads: true, otherWords: '', count: 1, people: [{ text: 'anna', personCount: 1 }] });
    expect(seen[1]).toMatchObject({ status: 'timeout', reads: false, otherWords: 'beach', people: [] });
  });

  it('builds the follow-up query from the other names and words', () => {
    expect(remainingQuery([{ text: 'a' }, { text: 'b' }], 0, ' x ')).toBe('b, x');
    expect(remainingQuery([{ text: 'a' }], 0, '')).toBe('');
  });
});

describe('several people shown together', () => {
  it('shows them with showPeople, resetting the rest like showPerson', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, set_id: 4 }, search: 'x', sort: 'set_order' });
    useBrowse.getState().showPeople([2, 1, 2]);
    const s = useBrowse.getState();
    expect(s.filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [2, 1] });
    expect([s.search, s.sort, s.mode]).toEqual(['', 'taken_desc', 'browse']);
    // A face of one of them shows that person alone (existing rule).
    expect(scopeShown(s.filter, { person: 1 })).toBe(false);
  });

  it('titles the view "Anna and Ben", and stays short with many names', () => {
    useBrowse.getState().showPeople([1, 2]);
    const { rerender } = render(<FolderTitle />);
    expect(plain(screen.getByTestId('folder-title-text').textContent ?? '')).toContain('Anna and Ben');
    act(() => useBrowse.getState().showPeople([1, 2, 3, 4]));
    rerender(<FolderTitle />);
    expect(plain(screen.getByTestId('folder-title-text').textContent ?? '')).toContain('Anna, Ben, אורי and 1 more');
    expect(plain(screen.getByTestId('folder-title-text').getAttribute('title') ?? '')).toBe('Anna, Ben, אורי and Carl');
    expect(plain(joinNames(['Anna', 'Ben', 'אורי']))).toBe('Anna, Ben and אורי');
  });

  it('removing one chip keeps the other people', async () => {
    useBrowse.getState().showPeople([1, 2, 4]);
    render(<FilterChips />);
    await userEvent.click(screen.getByRole('button', { name: 'Remove Ben from the filter' }));
    expect(useBrowse.getState().filter.person_ids).toEqual([1, 4]);
  });
});

describe('choosing people in the panel', () => {
  async function open() {
    render(<PeoplePanel />);
    await screen.findAllByTestId('person-row');
    await userEvent.click(await screen.findByTestId('people-choose'));
  }

  it('has no effect on the list until chosen, and a row click opens the person as before', async () => {
    render(<PeoplePanel />);
    expect(screen.queryByTestId('people-choose-bar')).toBeNull();
    await userEvent.click((await screen.findAllByTestId('person-row'))[0]!);
    expect(await screen.findByTestId('person-detail')).toBeInTheDocument();
  });

  it('counts the chosen, shows them together and clears', async () => {
    await open();
    const rows = screen.getAllByTestId('person-row');
    expect(rows[0]).toHaveAttribute('role', 'checkbox');
    expect(rows[0]).toHaveAttribute('aria-label', 'Include Anna');
    expect(screen.getByTestId('people-show-together')).toBeDisabled();
    await userEvent.click(rows[0]!);
    expect(screen.getByTestId('people-show-together')).toBeDisabled();
    await userEvent.click(rows[2]!);
    expect(plain(screen.getByTestId('people-chosen-count').textContent ?? '')).toContain('2 chosen');
    expect(rows[2]).toHaveAttribute('aria-checked', 'true');
    await userEvent.click(screen.getByTestId('people-show-together'));
    expect(useBrowse.getState().filter.person_ids).toEqual([1, 3]);
    await waitFor(() => expect(screen.getAllByTestId('person-row')[2]).toHaveAttribute('data-shown', 'true'));
    expect(screen.queryByTestId('person-detail')).toBeNull();
    await userEvent.click(screen.getByTestId('people-choose-clear'));
    expect(plain(screen.getByTestId('people-chosen-count').textContent ?? '')).toContain('0 chosen');
    expect(screen.getByTestId('people-choose')).toHaveFocus();
    expect(post).not.toHaveBeenCalled();
  });

  it('works from the keyboard and ends without keeping the choice', async () => {
    await open();
    screen.getAllByTestId('person-row')[1]!.focus();
    await userEvent.keyboard(' ');
    await userEvent.keyboard('{Enter}');
    expect(plain(screen.getByTestId('people-chosen-count').textContent ?? '')).toContain('0 chosen');
    await userEvent.keyboard(' ');
    expect(plain(screen.getByTestId('people-chosen-count').textContent ?? '')).toContain('1 chosen');
    await userEvent.click(screen.getByTestId('people-choose'));
    expect(screen.queryByTestId('people-choose-bar')).toBeNull();
    expect(useBrowse.getState().filter.person_ids).toBeUndefined();
  });

  it('stops at 20 people', async () => {
    const many = Array.from({ length: 22 }, (_, i) => person(100 + i, `P${i}`));
    get.mockImplementation((path: string) => Promise.resolve({ data: path === '/people' ? { items: many } : { items: [] }, response: { ok: true } }));
    await open();
    for (const row of screen.getAllByTestId('person-row').slice(0, 21)) await userEvent.click(row);
    expect(plain(screen.getByTestId('people-chosen-count').textContent ?? '')).toContain('20 chosen');
    expect(screen.getAllByTestId('person-row')[21]).toHaveAttribute('aria-disabled', 'true');
  });
});
