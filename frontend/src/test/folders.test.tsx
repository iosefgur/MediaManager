import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Folder } from '../api/types';

const folder = (id: number, name: string, parent: number | null, extra: Partial<Folder> = {}): Folder =>
  ({ id, name, parent_id: parent, relative_path: name, folder_count: 0, asset_count: 0, total_file_count: 0, total_bytes: 0, total_local_file_count: 0, total_local_bytes: 0, ...extra }) as Folder;

const TREE: Record<string, Folder[]> = {
  null: [folder(1, '2009', null, { folder_count: 1, total_file_count: 7, total_local_file_count: 2 }), folder(2, '2010', null, { folder_count: 0 })],
  '1': [folder(3, '06', 1, { folder_count: 1, total_file_count: 5 })],
  '3': [folder(4, '14', 3, { total_file_count: 5 }), folder(5, '15', 3)],
};

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));

import { FolderTree, folderTotal } from '../components/FolderTree';
import { FolderTitle } from '../components/FolderTitle';
import { GROUPS } from '../components/ShortcutsDialog';
import { folderTitleText, followRowId, trailDate } from '../lib/folderTitle';
import { goBack, startNavHistory } from '../state/nav';
import { useContextMenu } from '../state/contextMenu';
import { useBrowse } from '../state/browse';
import { onFolderKey } from '../state/folderKeys';
import { resetFolders, stepFolder, syncFolders, useFolders } from '../state/folders';
import { useNames } from '../state/names';
import { setTopDay, useTopDay } from '../state/topDay';
import { useUi } from '../state/ui';
import { DEFAULT_FILTER } from '../lib/filter';

beforeEach(() => {
  get.mockReset();
  get.mockImplementation((_path: string, opts: { params?: { query?: { parent_id?: number } } }) => {
    const key = String(opts?.params?.query?.parent_id ?? null);
    return Promise.resolve({ data: { items: TREE[key] ?? [] }, response: { ok: true } });
  });
  resetFolders();
  useNames.setState({ folders: {} });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  setTopDay(null);
});
afterEach(() => {
  document.body.innerHTML = '';
});

describe('choosing a folder', () => {
  it('clears the other filters, the set, the search and the mode, and keeps the sort', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, favourite: true, tag_ids: [3], set_id: 9, person_ids: [1] }, sort: 'name_asc', search: 'beach', mode: 'duplicates' });
    useBrowse.getState().chooseFolder(4);
    const s = useBrowse.getState();
    expect(s.filter).toEqual({ versions: 'latest', media_kind: 'image', folder_id: 4, include_subfolders: true });
    expect(s.sort).toBe('name_asc');
    expect(s.search).toBe('');
    expect(s.mode).toBe('browse');
    // Filters added afterwards work as before.
    s.patchFilter({ favourite: true });
    expect(useBrowse.getState().filter).toMatchObject({ folder_id: 4, favourite: true });
  });
  it('a set order becomes the date order, and similar mode ends', () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, set_id: 2 }, sort: 'set_order', mode: 'similar', similarTo: 5 });
    useBrowse.getState().chooseFolder(1, false);
    expect(useBrowse.getState()).toMatchObject({ sort: 'taken_desc', mode: 'browse', similarTo: null, filter: { folder_id: 1, include_subfolders: false } });
  });
  it('back and forward still restore the earlier state', () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const stop = startNavHistory();
    vi.setSystemTime(Date.now() + 5000);
    useBrowse.getState().patchFilter({ favourite: true });
    vi.setSystemTime(Date.now() + 5000);
    useBrowse.getState().chooseFolder(4);
    expect(useBrowse.getState().filter.favourite).toBeUndefined();
    goBack();
    expect(useBrowse.getState().filter).toMatchObject({ favourite: true });
    expect(useBrowse.getState().filter.folder_id).toBeUndefined();
    stop();
    vi.useRealTimers();
  });
});

describe('folder tree', () => {
  it('the total never becomes NaN when the server omits the local count', () => {
    const f = { ...folder(9, 'x', null, { total_file_count: 4 }) } as Partial<Folder>;
    delete f.total_local_file_count;
    expect(folderTotal(f as Folder)).toBe(4);
    expect(folderTotal({ ...f, total_file_count: undefined } as unknown as Folder)).toBe(0);
  });

  it('All photos (click and menu) leaves a set, the filters, search and mode, and keeps the sort', async () => {
    const dirty = () => useBrowse.setState({ filter: { ...DEFAULT_FILTER, folder_id: 2, set_id: 9, favourite: true, tag_ids: [3] }, sort: 'set_order', search: 'beach', mode: 'similar', similarTo: 5 });
    dirty();
    render(<FolderTree />);
    await screen.findAllByTestId('folder-row');
    await userEvent.click(screen.getByTestId('folder-all'));
    expect(useBrowse.getState()).toMatchObject({ filter: { versions: 'latest' }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
    expect(useBrowse.getState().filter).toEqual({ ...DEFAULT_FILTER });
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, folder_id: 2 }, sort: 'name_asc', mode: 'duplicates' });
    await userEvent.click(screen.getByTestId('folder-all'));
    expect(useBrowse.getState()).toMatchObject({ sort: 'name_asc', mode: 'browse' });
    expect(useBrowse.getState().filter.folder_id).toBeUndefined();
    dirty();
    fireEvent.contextMenu((await screen.findAllByTestId('folder-name'))[0]!);
    useContextMenu.getState().items.find((i) => i.id === 'folder-all')!.onSelect!();
    expect(useBrowse.getState()).toMatchObject({ sort: 'taken_desc', search: '', mode: 'browse' });
    expect(useBrowse.getState().filter).toEqual({ ...DEFAULT_FILTER });
  });

  it('shows the total with subfolders, with an accessible explanation, and hides zero', async () => {
    render(<FolderTree />);
    const rows = await screen.findAllByTestId('folder-row');
    expect(rows).toHaveLength(2);
    const total = within(rows[0]!).getByTestId('folder-total');
    expect(total).toHaveTextContent('9');
    expect(total.getAttribute('title')).toBe('9 files, including subfolders');
    expect(within(rows[0]!).getByText('9 files, including subfolders')).toBeInTheDocument();
    expect(within(rows[1]!).queryByTestId('folder-total')).toBeNull();
  });

  it('keeps open folders and loaded children when the tab is left and shown again', async () => {
    const first = render(<FolderTree />);
    await userEvent.click((await screen.findAllByTestId('folder-toggle'))[0]!);
    await screen.findByText('06');
    first.unmount();
    get.mockClear();
    render(<FolderTree />);
    expect(screen.getByText('06')).toBeInTheDocument();
    expect(useFolders.getState().open.has(1)).toBe(true);
    await act(async () => undefined);
    expect(get).not.toHaveBeenCalled();
  });

  it('is cleared on sign-out', async () => {
    await syncFolders(1);
    expect(Object.keys(useFolders.getState().children)).toContain('null');
    resetFolders();
    expect(useFolders.getState().children).toEqual({});
    expect(useFolders.getState().open.size).toBe(0);
  });

  it('marks the current folder and scrolls it into view', async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    useBrowse.getState().chooseFolder(2);
    render(<FolderTree />);
    const name = (await screen.findAllByTestId('folder-name'))[1]!;
    expect(name).toHaveAttribute('aria-current', 'true');
    await waitFor(() => expect(scroll).toHaveBeenCalled());
    expect(name.closest('.tree-row')).toHaveClass('current');
  });

  it('a click chooses the folder and drops other filters', async () => {
    useBrowse.setState({ filter: { ...DEFAULT_FILTER, favourite: true } });
    render(<FolderTree />);
    await userEvent.click((await screen.findAllByTestId('folder-name'))[1]!);
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', media_kind: 'image', folder_id: 2, include_subfolders: true });
  });

  it('highlights the row of the day the grid shows, more lightly', async () => {
    useFolders.setState({ open: new Set([1, 3]) });
    useBrowse.getState().chooseFolder(1);
    render(<FolderTree />);
    await screen.findByText('14');
    act(() => setTopDay('2009-06-14'));
    const row = (name: string) => screen.getByText(name).closest('.tree-row')!;
    await waitFor(() => expect(row('14')).toHaveClass('follow'));
    expect(row('2009')).toHaveClass('current');
    expect(row('06')).not.toHaveClass('follow');
  });
});

describe('next and previous folder', () => {
  it('goes through the visible rows, stepping over collapsed folders', async () => {
    const choose = () => useBrowse.getState().filter.folder_id;
    await stepFolder(1);
    expect(choose()).toBe(1);
    await stepFolder(1);
    expect(choose()).toBe(2);
    await stepFolder(1);
    expect(choose()).toBe(2);
    await stepFolder(-1);
    expect(choose()).toBe(1);
  });
  it('starts at the last row going up with nothing chosen, and loads the root first', async () => {
    expect(useFolders.getState().children).toEqual({});
    await stepFolder(-1);
    expect(useBrowse.getState().filter.folder_id).toBe(2);
    expect(get).toHaveBeenCalled();
  });
  it('includes expanded children', async () => {
    useFolders.setState({ open: new Set([1]) });
    await syncFolders(5);
    useBrowse.getState().chooseFolder(1);
    await stepFolder(1);
    expect(useBrowse.getState().filter.folder_id).toBe(3);
  });
});

describe('folder keys', () => {
  const key = (init: KeyboardEventInit, target: EventTarget = document.body) => {
    const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
    Object.defineProperty(e, 'target', { value: target });
    return e;
  };
  beforeEach(() => {
    useUi.setState({ sidebarOpen: false, sidebarTab: 'people', folderFocusRequest: 0 });
  });
  it('G opens the sidebar on the folders tab and asks for the focus', () => {
    expect(onFolderKey(key({ key: 'g' }))).toBe(true);
    expect(useUi.getState()).toMatchObject({ sidebarOpen: true, sidebarTab: 'folders', folderFocusRequest: 1 });
  });
  it('Alt+Down and Alt+Up are taken, other combinations are not', () => {
    expect(onFolderKey(key({ key: 'ArrowDown', altKey: true }))).toBe(true);
    expect(onFolderKey(key({ key: 'ArrowUp', altKey: true }))).toBe(true);
    expect(onFolderKey(key({ key: 'ArrowLeft', altKey: true }))).toBe(false);
    expect(onFolderKey(key({ key: 'ArrowRight', altKey: true }))).toBe(false);
    expect(onFolderKey(key({ key: 'ArrowDown' }))).toBe(false);
    expect(onFolderKey(key({ key: 'g', ctrlKey: true }))).toBe(false);
    expect(onFolderKey(key({ key: 'g', altKey: true }))).toBe(false);
    expect(onFolderKey(key({ key: 'G', shiftKey: true }))).toBe(false);
  });
  it('do nothing while typing', () => {
    for (const tag of ['input', 'textarea', 'select']) {
      expect(onFolderKey(key({ key: 'g' }, document.createElement(tag)))).toBe(false);
    }
    expect(useUi.getState().folderFocusRequest).toBe(0);
  });
  it('do nothing with a dialog, menu, viewer or slideshow open', () => {
    const cases = ['<div role="dialog"></div>', '<ul role="menu"></ul>', '<div data-testid="viewer"></div>', '<div class="slideshow"></div>'];
    for (const html of cases) {
      document.body.innerHTML = html;
      expect(onFolderKey(key({ key: 'g' }))).toBe(false);
      expect(onFolderKey(key({ key: 'ArrowDown', altKey: true }))).toBe(false);
    }
  });
  it('are listed in the shortcut dialog in their own group', () => {
    const group = GROUPS.find((g) => g.title === 'keysFolders')!;
    const keys = group.rows.map((r) => r[0]).join(' | ');
    for (const k of ['Alt+↓', 'G', 'Enter', 'Home']) expect(keys).toContain(k);
  });
});

describe('folder title text', () => {
  it('shows a full date, a month, or the name as it is', () => {
    expect(folderTitleText(['2009', '06', '14'], '-')).toBe('Sunday, June 14, 2009');
    expect(folderTitleText(['2009', '06'], '-')).toBe('June 2009');
    expect(folderTitleText(['2009'], '-')).toBe('2009');
    expect(folderTitleText(['2009', '06', '14', 'Trip'], '-')).toBe('Trip');
    expect(folderTitleText(['2009', '06', '31'], '-')).toBe('31');
    expect(folderTitleText(['2009', '13'], '-')).toBe('13');
    expect(folderTitleText(['2009', 'June', '14'], '-')).toBe('14');
    expect(folderTitleText(['2009', '06', '2009-06-14'], '-')).toBe('2009-06-14');
    expect(folderTitleText(['Trips', '06', '14'], '-')).toBe('14');
    expect(folderTitleText(['טיול'], '-')).toBe('טיול');
    expect(folderTitleText([], 'fallback')).toBe('fallback');
    expect(trailDate(['2009', '02', '29'])).toBeNull();
    expect(trailDate(['2008', '02', '29'])).toEqual({ y: 2008, m: 2, d: 29 });
  });
});

describe('following row', () => {
  const kids: Record<number, { id: number; name: string }[]> = {
    1: [{ id: 3, name: '06' }, { id: 6, name: '07' }],
    3: [{ id: 4, name: '14' }],
  };
  const run = (trail: string[], id: number, day: string, open: number[]) =>
    followRowId(trail, id, day, (i) => kids[i], (i) => open.includes(i));
  it('finds the day row, or the nearest visible ancestor', () => {
    expect(run(['2009'], 1, '2009-06-14', [1, 3])).toBe(4);
    expect(run(['2009'], 1, '2009-06-14', [1])).toBe(3);
    expect(run(['2009'], 1, '2009-06-14', [])).toBeNull();
    expect(run(['2009'], 1, '2009-07-02', [1, 6])).toBe(6);
  });
  it('finds nothing when the day is outside the chosen folder or undated', () => {
    expect(run(['2009'], 1, '2010-06-14', [1, 3])).toBeNull();
    expect(run(['2009', '06'], 3, '2009-07-14', [3])).toBeNull();
    expect(run(['2009'], 1, 'undated', [1])).toBeNull();
    expect(run(['2009', '06', '14'], 4, '2009-06-14', [4])).toBeNull();
  });
});

describe('folder title', () => {
  function choose(trail: { id: number; name: string; parent: number | null; hasChildren?: boolean }[], id: number) {
    useNames.setState({ folders: Object.fromEntries(trail.map((f) => [f.id, { name: f.name, parent: f.parent, hasChildren: f.hasChildren }])) });
    useBrowse.getState().chooseFolder(id);
  }
  const trail = [
    { id: 1, name: '2009', parent: null, hasChildren: true },
    { id: 3, name: '06', parent: 1, hasChildren: true },
    { id: 4, name: '14', parent: 3, hasChildren: false },
  ];

  it('shows the date of a day folder with the path under it, not as a live region', async () => {
    choose(trail, 4);
    get.mockResolvedValue({ data: { items: [] }, response: { ok: true } });
    render(<FolderTitle />);
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('Sunday, June 14, 2009');
    expect(screen.getByTestId('folder-path')).toHaveTextContent('2009 › 06 › 14');
    expect(screen.getByTestId('folder-title').closest('[aria-live]')).toBeNull();
    expect(screen.getByTestId('folder-title-text').getAttribute('aria-live')).toBeNull();
  });

  it('follows the day at the top when the folder has subfolders', () => {
    choose(trail, 1);
    render(<FolderTitle />);
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('2009');
    act(() => setTopDay('2009-06-14'));
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('Sunday, June 14, 2009');
    expect(screen.getByTestId('folder-path')).toHaveTextContent('2009');
    act(() => setTopDay('undated'));
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('No date');
    act(() => setTopDay(null));
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('2009');
  });

  it('does not follow in a leaf folder or when only this folder is shown', () => {
    choose(trail, 4);
    render(<FolderTitle />);
    act(() => setTopDay('2009-06-15'));
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('Sunday, June 14, 2009');
    act(() => useBrowse.getState().chooseFolder(1, false));
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('2009');
  });

  it('says All photos without a folder, and the top day only changes the store when the day changes', () => {
    render(<FolderTitle />);
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('All photos');
    const seen = vi.fn();
    const off = useTopDay.subscribe(seen);
    setTopDay('2009-06-14');
    setTopDay('2009-06-14');
    setTopDay('2009-06-15');
    off();
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it('shows Hebrew names as they are, with automatic direction', () => {
    choose([{ id: 1, name: 'טיול', parent: null }], 1);
    render(<FolderTitle />);
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('טיול');
    expect(screen.getByTestId('folder-title-text')).toHaveAttribute('dir', 'auto');
  });
});

describe('style sheet', () => {
  let css = '';
  beforeAll(async () => {
    // The project has no Node type definitions; the test runner does run on Node.
    // @ts-expect-error node types are not installed
    const fs = (await import('node:fs')) as { readFileSync: (p: string, enc: string) => string };
    css = fs.readFileSync(`${(import.meta as unknown as { dirname: string }).dirname}/../styles.css`, 'utf8');
  });
  it('styles the selected view button and the current folder', () => {
    expect(css).toMatch(/\.seg button\[aria-pressed='true'\]\s*\{[^}]*var\(--accent\)[^}]*font-weight: 700/);
    expect(css).toMatch(/\.tree-row\.current\s*\{[^}]*var\(--accent\)/);
    expect(css).toMatch(/\.tree-row\.follow/);
  });
  it('moves slideshow pictures with transform, opacity and clip-path only', () => {
    const frames = css.match(/@keyframes ss-[\s\S]*?\}\s*\}/g) ?? [];
    expect(frames.length).toBeGreaterThan(10);
    for (const f of frames) expect(f).not.toMatch(/\b(left|top|width|height|margin)\s*:/);
  });
});
