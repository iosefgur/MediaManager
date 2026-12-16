import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useRef } from 'react';

import { SearchBox } from '../components/SearchBox';
import { addSearch, HISTORY_MAX, matchSearches, normalizeHistory, removeSearch } from '../lib/searchHistory';
import { countText } from '../lib/listCount';
import { classifyRead } from '../data/searchRead';
import { historyScope, loadSearchHistory, saveSearchHistory } from '../platform/searchHistory';
import { resetBrowse, useBrowse } from '../state/browse';
import { useEditors } from '../state/editors';
import { DEFAULT_FILTER } from '../lib/filter';
import { useSession } from '../state/session';
import type { SearchInfo } from '../data/queries';

function Box() {
  const ref = useRef<HTMLInputElement>(null);
  return <SearchBox inputRef={ref} />;
}

beforeEach(() => {
  localStorage.clear();
  useBrowse.setState({ search: '' });
  useSession.setState({ server: 'http://srv', user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
});

describe('search history logic', () => {
  it('keeps the newest first, moves a repeat to the top and stops at 30', () => {
    let list: string[] = [];
    for (let i = 0; i < 35; i++) list = addSearch(list, `q${i}`);
    expect(list).toHaveLength(HISTORY_MAX);
    expect(list[0]).toBe('q34');
    list = addSearch(list, '  Q20 ');
    expect(list[0]).toBe('Q20');
    expect(list.filter((x) => x.toLowerCase() === 'q20')).toHaveLength(1);
    expect(addSearch(['a'], '   ')).toEqual(['a']);
    expect(removeSearch(['a', 'b'], 'a')).toEqual(['b']);
  });

  it('narrows by what is typed, also in Hebrew, and cleans stored values', () => {
    expect(matchSearches(['Dana snow', 'בים', 'beach'], 'ים')).toEqual(['בים']);
    expect(matchSearches(['a', 'b'], '')).toEqual(['a', 'b']);
    expect(normalizeHistory(['a', 5, 'A', 'b', null])).toEqual(['a', 'b']);
    expect(normalizeHistory('x')).toEqual([]);
  });

  it('stores a list per server and account', () => {
    const a = historyScope('http://srv', 1);
    const b = historyScope('http://srv', 2);
    saveSearchHistory(a, ['one']);
    expect(loadSearchHistory(a)).toEqual(['one']);
    expect(loadSearchHistory(b)).toEqual([]);
    expect(loadSearchHistory(historyScope('http://srv', undefined))).toEqual([]);
  });
});

describe('search box with history', () => {
  beforeEach(() => saveSearchHistory(historyScope('http://srv', 1), ['beach', 'Dana and Omer', 'snow']));

  it('opens on focus, narrows by typing, runs with the arrows and Enter', async () => {
    render(<Box />);
    const input = screen.getByRole('combobox');
    await userEvent.click(input);
    expect(screen.getAllByTestId('search-history-item').map((e) => e.textContent)).toEqual(['beach', 'Dana and Omer', 'snow']);
    await userEvent.type(input, 'sn');
    expect(screen.getAllByTestId('search-history-item')).toHaveLength(1);
    await userEvent.clear(input);
    await userEvent.keyboard('{ArrowDown}{ArrowDown}{Enter}');
    expect(useBrowse.getState().search).toBe('Dana and Omer');
    expect(screen.queryByTestId('search-history')).toBeNull();
    expect(loadSearchHistory(historyScope('http://srv', 1))[0]).toBe('Dana and Omer');
  });

  it('closes with Esc, removes one, clears all', async () => {
    render(<Box />);
    const input = screen.getByRole('combobox');
    await userEvent.click(input);
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('search-history')).toBeNull();
    await userEvent.click(input);
    await userEvent.click(screen.getAllByTestId('search-history-remove')[0]!);
    expect(loadSearchHistory(historyScope('http://srv', 1))).toEqual(['Dana and Omer', 'snow']);
    await userEvent.keyboard('{ArrowDown}{Delete}');
    expect(loadSearchHistory(historyScope('http://srv', 1))).toEqual(['snow']);
    await userEvent.click(screen.getByTestId('search-history-clear'));
    expect(loadSearchHistory(historyScope('http://srv', 1))).toEqual([]);
  });

  it('records only submitted searches, and another account sees none', async () => {
    render(<Box />);
    await userEvent.type(screen.getByRole('combobox'), 'new words');
    expect(loadSearchHistory(historyScope('http://srv', 1))).not.toContain('new words');
    await userEvent.keyboard('{Enter}');
    expect(loadSearchHistory(historyScope('http://srv', 1))[0]).toBe('new words');
    act(() => useSession.setState({ user: { id: 2, username: 'b', display_name: 'B', role: 'member', is_active: true } }));
    await userEvent.click(screen.getByRole('combobox'));
    expect(screen.queryByTestId('search-history')).toBeNull();
  });
});

describe('reading and counting', () => {
  const base: SearchInfo = { query: 'q', status: 'used', reads: true, people: [], otherWords: 'x', count: 1, total: 1, totalIsMinimum: false, weakCount: 0, limit: 500 };
  const p = (n: number) => ({ text: 'a', persons: Array.from({ length: n }, (_, i) => ({ id: i + 1, name: 'A' })), personCount: n });

  it('shows names only as a list, and keeps ranked results for words or names the filter cannot hold', () => {
    expect(classifyRead({ ...base, people: [p(1)], otherWords: '' }).kind).toBe('names');
    expect(classifyRead({ ...base, people: [p(1), p(2)], otherWords: '' }).personAny).toEqual([[1], [1, 2]]);
    expect(classifyRead({ ...base, people: [p(1)], otherWords: 'snow' }).kind).toBe('results');
    expect(classifyRead({ ...base, people: [{ ...p(2), personCount: 30 }], otherWords: '' }).kind).toBe('results');
    expect(classifyRead({ ...base, reads: false }).kind).toBe('results');
  });

  it('words the count', () => {
    expect(countText({ kind: 'found', n: 1, min: false, shown: 1 })).toBe('1 photo');
    expect(countText({ kind: 'found', n: 1000, min: true, shown: 1000 })).toBe('1,000+ photos');
    expect(countText({ kind: 'found', n: 1200, min: false, shown: 500 })).toBe('Best 500 of 1,200');
  });
});

describe('search history fixes', () => {
  beforeEach(() => saveSearchHistory(historyScope('http://srv', 1), ['beach', 'snow']));

  it('draws the list outside the top bar, which would clip it', async () => {
    render(<Box />);
    await userEvent.click(screen.getByRole('combobox'));
    const list = screen.getByTestId('search-history');
    expect(list.closest('form')).toBeNull();
    expect(list.parentElement).toBe(document.body);
    await userEvent.click(screen.getAllByTestId('search-history-item')[0]!);
    expect(useBrowse.getState().search).toBe('beach');
  });

  it('lists everything when the box still holds the last search, and narrows only by typing', async () => {
    useBrowse.setState({ search: 'snow' });
    render(<Box />);
    await userEvent.click(screen.getByRole('combobox'));
    expect(screen.getAllByTestId('search-history-item')).toHaveLength(2);
    await userEvent.type(screen.getByRole('combobox'), 'x');
    expect(screen.queryByTestId('search-history')).toBeNull();
  });

  it('starts from all photos again after the account changes', () => {
    useBrowse.setState({ search: 'beach', filter: { ...DEFAULT_FILTER, person_ids: [3] }, searchSort: 'best', includeWeak: true });
    resetBrowse();
    expect(useBrowse.getState()).toMatchObject({ search: '', filter: DEFAULT_FILTER, searchSort: 'taken_desc', includeWeak: false, mode: 'browse' });
  });

  it('does not look for editors in a browser, which would only end in an error message', async () => {
    const detect = vi.fn();
    useEditors.setState({ detect });
    await useEditors.getState().load();
    expect(detect).not.toHaveBeenCalled();
  });
});
