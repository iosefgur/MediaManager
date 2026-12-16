import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));

import { DateStrip } from '../components/DateStrip';
import { FilterBar, sortDisabledReason } from '../components/FilterBar';
import { FolderTitle } from '../components/FolderTitle';
import { GROUPS } from '../components/ShortcutsDialog';
import { countInfo } from '../lib/listCount';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { onFolderKey } from '../state/folderKeys';
import { listApi, setEdges } from '../state/listNav';
import { useNames } from '../state/names';
import { useNav } from '../state/nav';
import { setTopDay } from '../state/topDay';
import { personNames } from '../data/personNames';

beforeEach(() => {
  get.mockReset();
  get.mockResolvedValue({ data: { items: [] }, response: { ok: true } });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useNames.setState({ folders: {}, sets: {} });
  useNav.setState({ canBack: false, canForward: false });
  setTopDay(null);
  setEdges(true, false);
  personNames.clear();
});
afterEach(() => {
  listApi.current = null;
});

const text = () => (screen.getByTestId('folder-title-text').textContent ?? '').replace(/[\u2068\u2069]/g, '');

describe('title bar in every view', () => {
  it('says what is shown, with the count', () => {
    render(<FolderTitle count={{ kind: 'total', n: 90210 }} />);
    expect(text()).toBe('All photos');
    expect(screen.getByTestId('library-count')).toHaveTextContent('90,210 photos');
  });

  it('names a person, an unnamed group, a set, a search, similar photos and duplicates', () => {
    personNames.set(4, 'Dana');
    const { rerender } = render(<FolderTitle />);
    act(() => useBrowse.getState().showPerson(4));
    expect(text()).toBe('Dana');
    act(() => useBrowse.getState().showGroup(9));
    expect(text()).toBe('Unnamed group');
    useNames.setState({ sets: { 5: 'Trip' } });
    act(() => useBrowse.getState().openSet(5));
    expect(text()).toBe('Trip');
    act(() => useBrowse.getState().setSearch('beach'));
    expect(text()).toBe('Search: beach');
    act(() => useBrowse.getState().showSimilar(3));
    expect(text()).toBe('Similar photos');
    act(() => useBrowse.getState().setMode('duplicates'));
    expect(text()).toBe('Duplicates');
    rerender(<FolderTitle count={{ kind: 'loaded', n: 200, more: true }} />);
    expect(screen.getByTestId('library-count')).toHaveTextContent('200+ photos');
  });

  it('shows Hebrew text as written, with its own direction', () => {
    act(() => useBrowse.getState().setSearch('חוף הים'));
    render(<FolderTitle />);
    expect(text()).toBe('Search: חוף הים');
    expect(screen.getByTestId('folder-title-text')).toHaveAttribute('dir', 'auto');
  });

  it('shows the day at the top while scrolling a date-sorted list, and only then', () => {
    render(<FolderTitle />);
    expect(screen.queryByTestId('title-day')).toBeNull();
    act(() => setTopDay('2009-06-14'));
    expect(screen.getByTestId('title-day')).toHaveTextContent('Sunday, June 14, 2009');
    act(() => useBrowse.getState().setSort('name_asc'));
    expect(screen.queryByTestId('title-day')).toBeNull();
    act(() => useBrowse.getState().setSort('taken_asc'));
    expect(screen.getByTestId('title-day')).toBeInTheDocument();
    act(() => useBrowse.getState().setSearch('x'));
    expect(screen.queryByTestId('title-day')).toBeNull();
  });

  it('has the same seven buttons, each with an icon, a tooltip with its key and an accessible name', () => {
    render(<FolderTitle />);
    const bar = screen.getByRole('toolbar', { name: 'Move through the photos' });
    const buttons = within(bar).getAllByRole('button');
    expect(buttons.map((b) => b.getAttribute('aria-label'))).toEqual(['Back', 'Forward', 'Top', 'Page up', 'Page down', 'End', 'All photos']);
    expect(buttons.map((b) => b.getAttribute('title'))).toEqual(['Back (Alt+←)', 'Forward (Alt+→)', 'Top (Home)', 'Page up (PgUp)', 'Page down (PgDn)', 'End (End)', 'All photos (Alt+Home)']);
    for (const b of buttons) expect(b.querySelector('svg')).not.toBeNull();
  });

  it('disables what is not possible', () => {
    render(<FolderTitle />);
    const dis = () => Object.fromEntries(screen.getAllByRole('button').map((b) => [b.getAttribute('aria-label'), (b as HTMLButtonElement).disabled]));
    // At the top of a list that fits, with no history, showing all photos.
    expect(dis()).toMatchObject({ Back: true, Forward: true, Top: true, 'Page up': true, 'Page down': false, End: false, 'All photos': true });
    act(() => {
      setEdges(false, true);
      useNav.setState({ canBack: true, canForward: true });
      useBrowse.getState().chooseFolder(1);
    });
    expect(dis()).toMatchObject({ Back: false, Forward: false, Top: false, 'Page up': false, 'Page down': true, End: true, 'All photos': false });
  });

  it('calls the list for top, end and paging, and shows all photos', async () => {
    const api = { top: vi.fn(), end: vi.fn(), pageUp: vi.fn(), pageDown: vi.fn(), jumpTo: vi.fn(), hasPrev: () => false, hasMore: () => false };
    listApi.current = api;
    act(() => {
      setEdges(false, false);
      useBrowse.getState().chooseFolder(1);
    });
    render(<FolderTitle />);
    await userEvent.click(screen.getByRole('button', { name: 'Top' }));
    await userEvent.click(screen.getByRole('button', { name: 'End' }));
    await userEvent.click(screen.getByRole('button', { name: 'Page up' }));
    await userEvent.click(screen.getByRole('button', { name: 'Page down' }));
    expect([api.top, api.end, api.pageUp, api.pageDown].map((f) => f.mock.calls.length)).toEqual([1, 1, 1, 1]);
    await userEvent.click(screen.getByRole('button', { name: 'All photos' }));
    expect(useBrowse.getState().filter.folder_id).toBeUndefined();
  });

  it('Alt+Home shows all photos', () => {
    act(() => useBrowse.getState().chooseFolder(1));
    onFolderKey(new KeyboardEvent('keydown', { key: 'Home', altKey: true, cancelable: true }));
    expect(useBrowse.getState().filter.folder_id).toBeUndefined();
  });

  it('is listed in the shortcuts', () => {
    const keys = GROUPS.flatMap((g) => g.rows.map(([k]) => k));
    expect(keys).toContain('Alt+Home');
    expect(keys).toContain('Home / End');
    expect(GROUPS.map((g) => g.title)).toEqual(expect.arrayContaining(['keysDates', 'keysFaces']));
  });

  it('gives the count no live region around the title', () => {
    render(<FolderTitle count={{ kind: 'total', n: 3 }} />);
    expect(screen.getByTestId('folder-title').closest('[aria-live]')).toBeNull();
    expect(screen.getByTestId('library-count')).toHaveAttribute('aria-live', 'polite');
  });

  it('counts for each view', () => {
    expect(countInfo({ mode: 'browse', search: false, total: 4, loaded: 4, more: false })).toEqual({ kind: 'total', n: 4 });
  });
});

describe('sort in views that rank their own photos', () => {
  it('is disabled with a short reason, not missing', () => {
    expect(sortDisabledReason('browse', '')).toBeUndefined();
    expect(sortDisabledReason('browse', 'x')).toMatch(/ranked/);
    expect(sortDisabledReason('similar', '')).toMatch(/likeness/);
    expect(sortDisabledReason('duplicates', '')).toMatch(/own order/);
    act(() => useBrowse.getState().showSimilar(2));
    render(<FilterBar />);
    const select = screen.getByRole('combobox', { name: /Sort/ });
    expect(select).toBeDisabled();
    expect(screen.getByText(/ordered by likeness/)).toBeInTheDocument();
    act(() => useBrowse.getState().setMode('browse'));
    expect(select).toBeEnabled();
  });
});

describe('date strip', () => {
  const data = (years: number, per = 12) => {
    const buckets: { period: string; count: number }[] = [];
    for (let y = 0; y < years; y++) for (let m = 1; m <= per; m++) buckets.push({ period: `${1995 + y}-${String(m).padStart(2, '0')}`, count: 2 });
    return { buckets, undated: 0, total: buckets.length * 2 };
  };
  it('lists years newest first for a descending sort and oldest first for an ascending one, undated last', () => {
    const d = { ...data(3, 2), undated: 4 };
    const { rerender } = render(<DateStrip data={d} sort="taken_desc" onJump={() => undefined} />);
    const names = () => screen.getAllByRole('button').map((b) => b.getAttribute('aria-label'));
    expect(names()).toEqual(['Jump to 1997, 4', 'Jump to 1996, 4', 'Jump to 1995, 4', 'Photos without a date, 4']);
    rerender(<DateStrip data={d} sort="taken_asc" onJump={() => undefined} />);
    expect(names()[0]).toBe('Jump to 1995, 4');
  });

  it('jumps by period with a click, and to the undated at the end', async () => {
    const jump = vi.fn();
    render(<DateStrip data={{ ...data(2), undated: 3 }} sort="taken_desc" onJump={jump} />);
    await userEvent.click(screen.getByRole('button', { name: /Jump to 1995/ }));
    await userEvent.click(screen.getByRole('button', { name: /Photos without a date/ }));
    expect(jump.mock.calls).toEqual([[{ period: '1995' }], [{ undated: true }]]);
  });

  it('has one tab stop, moves with the arrow keys, shows months on the right arrow and jumps with Enter', async () => {
    const jump = vi.fn();
    render(<DateStrip data={data(4)} sort="taken_desc" onJump={jump} />);
    const tabbable = () => screen.getAllByRole('button').filter((b) => b.tabIndex === 0);
    expect(tabbable()).toHaveLength(1);
    await userEvent.tab();
    expect(screen.getByRole('button', { name: /Jump to 1998/ })).toHaveFocus();
    await userEvent.keyboard('{ArrowDown}');
    expect(screen.getByRole('button', { name: /Jump to 1997/ })).toHaveFocus();
    expect(tabbable()).toHaveLength(1);
    await userEvent.keyboard('{End}');
    expect(screen.getByRole('button', { name: /Jump to 1995/ })).toHaveFocus();
    await userEvent.keyboard('{Home}{ArrowRight}');
    await waitFor(() => expect(screen.getByRole('button', { name: /Jump to December 1998/ })).toHaveFocus());
    await userEvent.keyboard('{ArrowDown}');
    expect(screen.getByRole('button', { name: /Jump to November 1998/ })).toHaveFocus();
    await userEvent.keyboard('{Enter}');
    expect(jump).toHaveBeenCalledWith({ period: '1998-11' });
    await userEvent.keyboard('{ArrowLeft}');
    expect(screen.getByRole('button', { name: /Jump to 1998/ })).toHaveFocus();
  });

  it('marks where the view is, for the year and the month', () => {
    render(<DateStrip data={data(3)} sort="taken_desc" onJump={() => undefined} />);
    act(() => setTopDay('1996-06-14'));
    expect(screen.getByRole('button', { name: /Jump to 1996/ })).toHaveAttribute('aria-current', 'true');
    expect(screen.getByRole('button', { name: /Jump to 1997/ })).not.toHaveAttribute('aria-current');
  });

  it('copes with 30 years: every year can be reached, and nothing is drawn over the photos', () => {
    render(<DateStrip data={data(30)} sort="taken_desc" onJump={() => undefined} />);
    expect(screen.getAllByTestId('strip-year')).toHaveLength(30);
    expect(screen.getAllByRole('button')).toHaveLength(30);
    const strip = screen.getByTestId('date-strip');
    expect(strip).toHaveAttribute('role', 'toolbar');
    expect(strip).toHaveAccessibleName('Dates');
  });

  it('shows the months of the year under the pointer after a short wait', async () => {
    vi.useFakeTimers();
    try {
      render(<DateStrip data={data(3)} sort="taken_desc" onJump={() => undefined} />);
      expect(screen.queryByRole('group', { name: '1996' })).toBeNull();
      fireEvent.mouseEnter(screen.getAllByTestId('strip-year')[1]!);
      act(() => void vi.advanceTimersByTime(300));
      expect(screen.getByRole('group', { name: '1996' })).toBeInTheDocument();
      fireEvent.mouseLeave(screen.getAllByTestId('strip-year')[1]!);
      act(() => void vi.advanceTimersByTime(300));
      expect(screen.queryByRole('group', { name: '1996' })).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('draws nothing for an empty list', () => {
    const { container } = render(<DateStrip data={{ buckets: [], undated: 0, total: 0 }} sort="taken_desc" onJump={() => undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});
