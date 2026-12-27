import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../api/errors';
import type { Folder, Source } from '../api/types';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const patch = vi.hoisted(() => vi.fn());
const del = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post, PATCH: patch, DELETE: del },
  call: async (p: Promise<{ data?: unknown; error?: { code?: string; details?: Record<string, unknown> }; response: { ok: boolean; status: number } }>) => {
    const r = await p;
    if (r.response.ok) return r.data;
    throw new ApiError((r.error?.code ?? 'unknown') as 'unknown', r.response.status, 'x', r.error?.details);
  },
}));

import { FolderTree } from '../components/FolderTree';
import { Settings } from '../components/Settings';
import { InfoPanel } from '../components/InfoPanel';
import { ScanNotice } from '../components/ScanNotice';
import { StatusBar } from '../components/StatusBar';
import { DEFAULT_FILTER } from '../lib/filter';
import { reasonText, sourceErrorText } from '../lib/sourceErrors';
import { useBrowse } from '../state/browse';
import { handleEvent, useLive } from '../state/events';
import { resetFolders, soleRoot, visibleFolders, useFolders } from '../state/folders';
import { folderPath, folderTrail, sourceName, useNames } from '../state/names';
import { stopScanReports, useScanNotice } from '../state/scanReport';
import { resetSources, useSources } from '../state/sources';
import { useSession } from '../state/session';
import { useToasts } from '../state/toast';
import { useUi } from '../state/ui';

const ok = (data: unknown, status = 200) => Promise.resolve({ data, response: { ok: true, status } });
const fail = (code: string, status: number, details?: Record<string, unknown>) => Promise.resolve({ error: { code, details }, response: { ok: false, status } });
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

const folder = (id: number, name: string, parent: number | null, source: number, extra: Partial<Folder> = {}): Folder =>
  ({ id, source_id: source, name, parent_id: parent, relative_path: parent === null ? '' : name, folder_count: 0, asset_count: 0, total_file_count: 0, total_bytes: 0, total_local_file_count: 0, total_local_bytes: 0, ...extra }) as Folder;

const source = (id: number, name: string, extra: Partial<Source> = {}): Source =>
  ({ id, name, path: `D:\\${name}`, scope: 'everything', first_year: null, root_folder_id: id * 100, available: true, watched: true, last_full_scan_at: null, created_at: '2026-12-01T00:00:00Z', removed_at: null, revision: 3, ...extra }) as Source;

const ONE: Record<string, Folder[]> = {
  null: [folder(100, 'Photo library', null, 1, { folder_count: 2 })],
  '100': [folder(1, '2009', 100, 1, { folder_count: 0 }), folder(2, '2010', 100, 1)],
};
const TWO: Record<string, Folder[]> = {
  null: [folder(100, 'Photo library', null, 1, { folder_count: 1, asset_count: 3, total_file_count: 88, total_local_file_count: 2 }), folder(200, 'משפחה', null, 2, { folder_count: 1 })],
  '100': [folder(1, '2009', 100, 1)],
  '200': [folder(5, 'Trip', 200, 2)],
};
function serve(tree: Record<string, Folder[]>) {
  get.mockImplementation((path: string, opts: { params?: { query?: { parent_id?: number; path?: string } } }) => {
    if (path === '/folders') return ok({ items: tree[String(opts?.params?.query?.parent_id ?? null)] ?? [] });
    if (path === '/sources') return ok({ items: [] });
    return ok({});
  });
}

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  patch.mockReset();
  del.mockReset();
  resetFolders();
  resetSources();
  stopScanReports();
  useNames.setState({ folders: {}, sourceCount: 1 });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useToasts.setState({ toasts: [] });
  useLive.setState({ status: null, epoch: 0, sourcesEpoch: 0, scan: null });
  useSession.setState({ user: { id: 1, role: 'admin', username: 'a', display_name: 'A' } as never });
  useUi.setState({ settings: null });
});

describe('folder tree and sources', () => {
  it('with one source the tree starts at its folders and shows no source level', async () => {
    serve(ONE);
    render(<FolderTree />);
    await waitFor(() => expect(screen.getAllByTestId('folder-row')).toHaveLength(2));
    expect(screen.getAllByTestId('folder-name').map((e) => e.textContent)).toEqual(['2009', '2010']);
    expect(screen.queryByText('Photo library')).not.toBeInTheDocument();
    expect(useNames.getState().sourceCount).toBe(1);
  });

  it('with two sources the source names are the top level, and choosing one shows the whole source', async () => {
    serve(TWO);
    render(<FolderTree />);
    await waitFor(() => expect(screen.getAllByTestId('folder-row')).toHaveLength(2));
    expect(screen.getAllByTestId('folder-name').map((e) => e.querySelector('.name')!.textContent)).toEqual(['Photo library', 'משפחה']);
    expect(useNames.getState().sourceCount).toBe(2);
    fireEvent.click(screen.getAllByTestId('folder-name')[1]!);
    expect(useBrowse.getState().filter).toMatchObject({ folder_id: 200, include_subfolders: true });
    fireEvent.click(screen.getAllByTestId('folder-toggle')[1]!);
    await waitFor(() => expect(screen.getAllByTestId('folder-row')).toHaveLength(3));
    expect(screen.getAllByTestId('folder-row')[2]).toHaveAttribute('aria-level', '2');
  });

  it('marks an unavailable source', async () => {
    serve(TWO);
    useLive.setState({ status: { unavailable_source_ids: [2] } as never });
    render(<FolderTree />);
    await waitFor(() => expect(screen.getAllByTestId('folder-row')).toHaveLength(2));
    const marks = screen.getAllByTestId('source-unavailable');
    expect(marks).toHaveLength(1);
    expect(within(screen.getAllByTestId('folder-row')[1]!).getByTestId('source-unavailable')).toBeInTheDocument();
  });

  it('visibleFolders and soleRoot', () => {
    expect(soleRoot(ONE['null'])?.id).toBe(100);
    expect(soleRoot(TWO['null'])).toBeNull();
    expect(soleRoot([folder(1, '2009', null, 1, { relative_path: '2009' })])).toBeNull();
    expect(visibleFolders(ONE, new Set()).map((v) => [v.folder.id, v.depth])).toEqual([[1, 0], [2, 0]]);
    expect(visibleFolders(TWO, new Set([200])).map((v) => [v.folder.id, v.depth])).toEqual([[100, 0], [200, 0], [5, 1]]);
  });

  it('trails leave the source out; paths put its name first only with two sources', () => {
    useNames.getState().addFolders([...TWO['null']!, ...TWO['100']!, ...TWO['200']!]);
    const f = useNames.getState().folders;
    expect(folderTrail(f, 5)).toEqual(['Trip']);
    expect(folderTrail(f, 200)).toEqual(['משפחה']);
    expect(folderPath(f, 5, 2)).toEqual(['משפחה', 'Trip']);
    expect(folderPath(f, 5, 1)).toEqual(['Trip']);
    expect(folderPath(f, 200, 2)).toEqual(['משפחה']);
    expect(sourceName(f, 2)).toBe('משפחה');
  });

  it('shows the source name before the path of a file only with two sources', () => {
    useNames.getState().addFolders([...TWO['null']!]);
    useNames.getState().setSourceCount(2);
    const asset = {
      id: 1, files: [{ id: 9, source_id: 2, file_name: 'a.jpg', relative_path: 'Trip/a.jpg', status: 'present' }],
      tags: [], faces: [], descriptions: [], relations: [], set_ids: [], location: null, location_suggestions: [], camera: {}, byte_size: 1, mime_type: 'image/jpeg', revision: 1,
    };
    const { rerender } = render(<InfoPanel asset={asset as never} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(document.querySelector('.fpath')!.textContent).toContain('משפחה › Trip/');
    act(() => useNames.getState().setSourceCount(1));
    rerender(<InfoPanel asset={asset as never} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(document.querySelector('.fpath')!.textContent).not.toContain('משפחה');
  });
});

describe('events', () => {
  it('source.changed and a resync for source fetch everything again', () => {
    handleEvent({ type: 'source.changed', data: { source_id: 2, change: 'added' } } as never);
    expect(useLive.getState()).toMatchObject({ epoch: 1, sourcesEpoch: 1 });
    handleEvent({ type: 'resync', data: { reason: 'source' } } as never);
    expect(useLive.getState()).toMatchObject({ epoch: 2, sourcesEpoch: 2 });
  });

  it('a removed source that holds the chosen folder shows all photos', () => {
    useNames.getState().addFolders([...TWO['null']!, ...TWO['200']!]);
    useBrowse.getState().chooseFolder(5);
    handleEvent({ type: 'source.changed', data: { source_id: 1, change: 'removed' } } as never);
    expect(useBrowse.getState().filter.folder_id).toBe(5);
    handleEvent({ type: 'source.changed', data: { source_id: 2, change: 'removed' } } as never);
    expect(useBrowse.getState().filter.folder_id).toBeUndefined();
  });
});

describe('notice and status by source', () => {
  it('splits the new-photos notice by source when there are two or more, and Show opens one source', () => {
    useNames.getState().addFolders([...TWO['null']!]);
    useScanNotice.setState({
      notice: {
        after: 4, through: 6, added: 12, changed: 3, processing: 0, videosAdded: 0, videosChanged: 0,
        bySource: [{ source_id: 1, photos_added: 10, photos_changed: 3, videos_added: 0, videos_changed: 0 }, { source_id: 2, photos_added: 2, photos_changed: 0, videos_added: 0, videos_changed: 0 }],
      },
    });
    render(<ScanNotice />);
    const rows = screen.getAllByTestId('scan-source');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Photo library: 10 new photos, 3 changed');
    expect(rows[1]).toHaveTextContent('משפחה: 2 new photos');
    fireEvent.click(within(rows[1]!).getByTestId('scan-show-source'));
    expect(useBrowse.getState().filter.found_by_scans).toEqual({ after: 4, through: 6, source_id: 2 });
  });

  it('keeps the plain notice for one source', () => {
    useScanNotice.setState({ notice: { after: 4, through: 6, added: 12, changed: 3, processing: 0, videosAdded: 0, videosChanged: 0, bySource: [{ source_id: 1, photos_added: 12, photos_changed: 3, videos_added: 0, videos_changed: 0 }] } });
    render(<ScanNotice />);
    expect(screen.queryByTestId('scan-sources')).not.toBeInTheDocument();
    expect(screen.getByTestId('scan-notice')).toHaveTextContent('12 new photos, 3 changed');
    fireEvent.click(screen.getByTestId('scan-show'));
    expect(useBrowse.getState().filter.found_by_scans).toEqual({ after: 4, through: 6 });
  });

  it('names the unreachable sources in the status bar', () => {
    useNames.getState().addFolders([...TWO['null']!]);
    useNames.getState().setSourceCount(2);
    useLive.setState({ status: { worker_online: false, library_available: false, unavailable_source_ids: [2], library_writable: false } as never });
    render(<StatusBar />);
    expect(screen.getByTestId('library-unavailable')).toHaveTextContent('Cannot read: משפחה');
    expect(screen.getByTestId('worker-state')).toBeInTheDocument();
  });
});

describe('error texts', () => {
  const err = (code: string, details?: Record<string, unknown>) => new ApiError(code as 'unknown', 409, 'x', details);
  it('chooses the message from the code and its details', () => {
    expect(sourceErrorText(err('path_unavailable', { reason: 'timeout' }))).toMatch(/did not answer in time/);
    expect(sourceErrorText(err('path_unavailable', { reason: 'access_denied' }))).toMatch(/not allowed/);
    expect(sourceErrorText(err('source_overlap', { reserved: true }))).toMatch(/program data/);
    expect(sourceErrorText(err('source_overlap', { source_id: 1 }))).toMatch(/inside another source/);
    expect(sourceErrorText(err('already_exists', { field: 'name' }))).toMatch(/already has that name/);
    expect(sourceErrorText(err('already_exists', { source_id: 1 }))).toMatch(/already a source/);
    expect(sourceErrorText(err('already_running'))).toMatch(/running or waiting/);
    expect(reasonText('inside_source')).toBe('Inside a source');
  });
});

function openTab() {
  useUi.setState({ settings: 'sources' });
  return render(<Settings />);
}

describe('Sources tab', () => {
  it('is for the admin only', () => {
    useSession.setState({ user: { id: 2, role: 'member' } as never });
    openTab();
    expect(screen.queryByTestId('settings-tab-sources')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sources-tab')).not.toBeInTheDocument();
  });

  it('lists sources with path, scope, counts, last check and availability, and removed ones apart', async () => {
    serve(TWO);
    await act(async () => { await useFolders.getState(); });
    useFolders.setState({ children: { null: TWO['null']! } });
    get.mockImplementation((path: string) => path === '/sources' ? ok({ items: [
      source(1, 'Photo library', { scope: 'year_folders', first_year: 1997, last_full_scan_at: '2026-12-20T10:00:00Z' }),
      source(2, 'משפחה', { available: false, watched: false }),
      source(3, 'Old', { removed_at: '2026-12-21T00:00:00Z', available: false }),
    ] }) : ok({}));
    useLive.setState({ status: { unavailable_source_ids: [2] } as never });
    openTab();
    await waitFor(() => expect(screen.getAllByTestId('source-row')).toHaveLength(2));
    const rows = screen.getAllByTestId('source-row');
    expect(within(rows[0]!).getByTestId('source-row-name')).toHaveTextContent('Photo library');
    expect(within(rows[0]!).getByTestId('source-row-path')).toHaveTextContent('D:\\Photo library');
    expect(within(rows[0]!).getByTestId('source-row-scope')).toHaveTextContent('Year folders from 1997');
    expect(within(rows[0]!).getByTestId('source-row-counts')).toHaveTextContent('90 photos');
    expect(within(rows[0]!).getByTestId('source-row-checked')).not.toHaveTextContent('never');
    expect(within(rows[0]!).queryByTestId('source-row-down')).not.toBeInTheDocument();
    expect(within(rows[1]!).getByTestId('source-row-scope')).toHaveTextContent('Everything in the folder');
    expect(within(rows[1]!).getByTestId('source-row-checked')).toHaveTextContent('never');
    expect(within(rows[1]!).getByTestId('source-row-down')).toBeInTheDocument();
    expect(screen.getAllByTestId('source-removed-row')).toHaveLength(1);
  });

  async function openAdd() {
    openTab();
    await waitFor(() => expect(screen.getByTestId('sources-tab')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('source-add-open'));
    await waitFor(() => expect(screen.getByTestId('folder-browser')).toBeInTheDocument());
  }

  const START = { path: null, parent_path: null, truncated: false, items: [
    { name: 'D: (Data)', path: 'D:\\', kind: 'drive', can_add: false, reason: 'contains_source', source_id: 1, removed_source_id: null },
    { name: 'E: (USB)', path: 'E:\\', kind: 'drive', can_add: true, reason: null, source_id: null, removed_source_id: null },
  ] };
  const E = { path: 'E:\\', parent_path: null, truncated: false, items: [
    { name: 'Holiday', path: 'E:\\Holiday', kind: 'folder', can_add: true, reason: null, source_id: null, removed_source_id: null },
    { name: 'Old photos', path: 'E:\\Old photos', kind: 'folder', can_add: true, reason: null, source_id: null, removed_source_id: 7 },
    { name: 'Library', path: 'E:\\Library', kind: 'folder', can_add: false, reason: 'is_source', source_id: 1, removed_source_id: null },
  ] };
  function browseMock() {
    get.mockImplementation((path: string, opts: { params?: { query?: { path?: string } } }) => {
      if (path === '/sources') return ok({ items: [] });
      if (path === '/server-folders') {
        const p = opts?.params?.query?.path;
        if (p === undefined) return ok(START);
        if (p === 'E:\\') return ok(E);
        if (p === 'Q:\\nope') return fail('path_unavailable', 409, { reason: 'not_found' });
        return ok({ path: p, parent_path: 'E:\\', truncated: true, items: [] });
      }
      return ok({});
    });
  }

  it('browses the server, shows why a folder cannot be added, and adds a new source', async () => {
    browseMock();
    post.mockReturnValue(ok({ ...source(4, 'Holiday'), restored: false, job_id: 5 }, 201));
    await openAdd();
    const rows = screen.getAllByTestId('browse-row');
    expect(within(rows[0]!).getByTestId('browse-choose')).toBeDisabled();
    expect(within(rows[0]!).getByTestId('browse-row-reason')).toHaveTextContent('Contains a source');
    fireEvent.click(within(rows[1]!).getByTestId('browse-open'));
    await waitFor(() => expect(screen.getByTestId('browse-current')).toHaveTextContent('E:\\'));
    const inner = screen.getAllByTestId('browse-row');
    expect(inner).toHaveLength(3);
    expect(within(inner[2]!).getByTestId('browse-choose')).toBeDisabled();
    expect(within(inner[2]!).getByTestId('browse-row-reason')).toHaveTextContent('Already a source');
    fireEvent.click(within(inner[0]!).getByTestId('browse-choose'));
    expect(screen.getByTestId('source-picked')).toHaveTextContent('E:\\Holiday');
    fireEvent.change(screen.getByTestId('source-name'), { target: { value: ' Holiday pics ' } });
    fireEvent.click(screen.getByTestId('scope-years'));
    fireEvent.change(screen.getByTestId('scope-first-year'), { target: { value: '2005' } });
    fireEvent.click(screen.getByTestId('source-add'));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith('/sources', { body: { path: 'E:\\Holiday', name: 'Holiday pics', scope: 'year_folders', first_year: 2005 } });
  });

  it('a new source includes everything by default and sends no name unless typed', async () => {
    browseMock();
    post.mockReturnValue(ok({ ...source(4, 'Holiday'), restored: false, job_id: 5 }, 201));
    await openAdd();
    fireEvent.click(within(screen.getAllByTestId('browse-row')[1]!).getByTestId('browse-open'));
    await waitFor(() => expect(screen.getAllByTestId('browse-row')).toHaveLength(3));
    fireEvent.click(within(screen.getAllByTestId('browse-row')[0]!).getByTestId('browse-choose'));
    fireEvent.click(screen.getByTestId('source-add'));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith('/sources', { body: { path: 'E:\\Holiday', scope: 'everything' } });
  });

  it('offers to bring back a removed source and sends only the path', async () => {
    browseMock();
    post.mockReturnValue(ok({ ...source(7, 'Old photos'), restored: true, job_id: 5 }));
    await openAdd();
    fireEvent.click(within(screen.getAllByTestId('browse-row')[1]!).getByTestId('browse-open'));
    await waitFor(() => expect(screen.getAllByTestId('browse-row')).toHaveLength(3));
    const row = screen.getAllByTestId('browse-row')[1]!;
    expect(within(row).getByTestId('browse-restore')).toBeInTheDocument();
    expect(within(row).getByTestId('browse-choose')).toHaveTextContent('Bring back');
    fireEvent.click(within(row).getByTestId('browse-choose'));
    expect(screen.getByTestId('source-restore-note')).toBeInTheDocument();
    expect(screen.queryByTestId('source-name')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('source-add'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/sources', { body: { path: 'E:\\Old photos' } }));
    await waitFor(() => expect(useToasts.getState().toasts.some((x) => /is back with its photos/.test(x.text))).toBe(true));
  });

  it('opens a typed path, reports an unreadable one and says when the list is cut', async () => {
    browseMock();
    await openAdd();
    fireEvent.change(screen.getByTestId('browse-path'), { target: { value: 'Q:\\nope' } });
    fireEvent.click(screen.getByTestId('browse-go'));
    await waitFor(() => expect(screen.getByTestId('browse-error')).toHaveTextContent('cannot find that folder'));
    fireEvent.change(screen.getByTestId('browse-path'), { target: { value: '\\\\nas\\family' } });
    fireEvent.click(screen.getByTestId('browse-go'));
    await waitFor(() => expect(screen.getByTestId('browse-truncated')).toBeInTheDocument());
    expect(screen.getByTestId('browse-up')).not.toBeDisabled();
  });

  it('looks up a typed folder and blocks it with the reason before adding', async () => {
    browseMock();
    await openAdd();
    fireEvent.change(screen.getByTestId('browse-path'), { target: { value: 'E:\\Library' } });
    fireEvent.click(screen.getByTestId('browse-go'));
    await waitFor(() => expect(screen.getByTestId('browse-reason')).toHaveTextContent('Already a source'));
    expect(screen.getByTestId('browse-choose-current')).toBeDisabled();
    fireEvent.change(screen.getByTestId('browse-path'), { target: { value: 'E:\\Holiday' } });
    fireEvent.click(screen.getByTestId('browse-go'));
    await waitFor(() => expect(screen.getByTestId('browse-current')).toHaveTextContent('E:\\Holiday'));
    await waitFor(() => expect(screen.queryByTestId('browse-reason')).not.toBeInTheDocument());
    expect(screen.getByTestId('browse-choose-current')).not.toBeDisabled();
  });

  it('shows the reason when adding fails', async () => {
    browseMock();
    post.mockReturnValue(fail('source_overlap', 409, { source_id: 1 }));
    await openAdd();
    fireEvent.click(within(screen.getAllByTestId('browse-row')[1]!).getByTestId('browse-open'));
    await waitFor(() => expect(screen.getAllByTestId('browse-row')).toHaveLength(3));
    fireEvent.click(screen.getByTestId('browse-choose-current'));
    fireEvent.click(screen.getByTestId('source-add'));
    await waitFor(() => expect(screen.getByTestId('source-error')).toHaveTextContent('inside another source'));
  });

  async function withSource() {
    get.mockImplementation((path: string) => path === '/sources' ? ok({ items: [source(2, 'Family', { revision: 9 })] }) : ok({}));
    openTab();
    await waitFor(() => expect(screen.getAllByTestId('source-row')).toHaveLength(1));
  }

  const preview = (extra: Record<string, number> = {}) => ({ source_id: 2, scope: 'year_folders', first_year: 2000, revision: 10, hide_images: 6238, hide_videos: 412, show_images: 0, show_videos: 0, ...extra });
  function withPreview(p: unknown) {
    get.mockImplementation((path: string) => path === '/sources' ? ok({ items: [source(2, 'Family', { revision: 9 })] }) : path === '/sources/{id}/scope-preview' ? ok(p) : ok({}));
  }

  it('renames and changes the scope: shows what is hidden, then saves with the previewed revision', async () => {
    patch.mockReturnValue(ok({ ...source(2, 'Family 2'), restored: false, job_id: 8 }));
    withPreview(preview());
    openTab();
    await waitFor(() => expect(screen.getAllByTestId('source-row')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('source-edit'));
    fireEvent.change(screen.getByTestId('source-name'), { target: { value: 'Family 2' } });
    fireEvent.click(screen.getByTestId('scope-years'));
    fireEvent.change(screen.getByTestId('scope-first-year'), { target: { value: '2000' } });
    await waitFor(() => expect(screen.getByTestId('scope-counts')).toHaveTextContent('This hides 6,238 photos and 412 videos.'));
    expect(get).toHaveBeenCalledWith('/sources/{id}/scope-preview', expect.objectContaining({ params: { path: { id: 2 }, query: { scope: 'year_folders', first_year: 2000 } } }));
    fireEvent.click(screen.getByTestId('source-save'));
    await waitFor(() => expect(patch).toHaveBeenCalled());
    expect(patch).toHaveBeenCalledWith('/sources/{id}', { params: { path: { id: 2 } }, body: { revision: 10, name: 'Family 2', scope: 'year_folders', first_year: 2000 } });
  });

  it('says what a wider scope shows again, and "no change" for zero', async () => {
    get.mockImplementation((path: string) => path === '/sources' ? ok({ items: [source(2, 'Family', { revision: 9, scope: 'year_folders', first_year: 2000 })] }) : ok(preview({ hide_images: 0, hide_videos: 0, show_images: 120, show_videos: 3 })));
    openTab();
    await waitFor(() => expect(screen.getAllByTestId('source-row')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('source-edit'));
    fireEvent.click(screen.getByTestId('scope-everything'));
    await waitFor(() => expect(screen.getByTestId('scope-counts')).toHaveTextContent('This shows 120 photos and 3 videos again.'));
  });

  it('counts again after a conflict and explains a running check', async () => {
    patch.mockReturnValueOnce(fail('conflict', 409)).mockReturnValueOnce(fail('already_running', 409));
    withPreview(preview());
    openTab();
    await waitFor(() => expect(screen.getAllByTestId('source-row')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('source-edit'));
    fireEvent.click(screen.getByTestId('scope-years'));
    fireEvent.change(screen.getByTestId('scope-first-year'), { target: { value: '2000' } });
    await waitFor(() => expect(screen.getByTestId('scope-counts')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('source-save'));
    await waitFor(() => expect(screen.getByTestId('source-error')).toHaveTextContent('changed meanwhile'));
    await waitFor(() => expect(screen.getByTestId('scope-counts')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('source-save'));
    await waitFor(() => expect(screen.getByTestId('source-error')).toHaveTextContent('running or waiting'));
  });

  it('points a source at a new path with a warning, and shows a refusal', async () => {
    patch.mockReturnValue(fail('already_running', 409));
    await withSource();
    fireEvent.click(screen.getByTestId('source-edit'));
    expect(screen.queryByTestId('source-path-note')).not.toBeInTheDocument();
    fireEvent.change(screen.getByTestId('source-path'), { target: { value: '/share/Family' } });
    expect(screen.getByTestId('source-path-note')).toHaveTextContent('other photos');
    fireEvent.click(screen.getByTestId('source-save'));
    await waitFor(() => expect(patch).toHaveBeenCalledWith('/sources/{id}', { params: { path: { id: 2 } }, body: { revision: 9, path: '/share/Family' } }));
    await waitFor(() => expect(screen.getByTestId('source-error')).toHaveTextContent('running or waiting'));
  });

  it('removing asks first, says photos are hidden and not deleted, then sends the revision', async () => {
    del.mockReturnValue(ok(source(2, 'Family', { removed_at: 'x' })));
    await withSource();
    fireEvent.click(screen.getByTestId('source-remove'));
    const dialog = screen.getByTestId('source-remove-dialog');
    expect(dialog).toHaveTextContent('hidden in the app. No photo or file is deleted');
    expect(del).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('source-remove-confirm'));
    await waitFor(() => expect(del).toHaveBeenCalledWith('/sources/{id}', { params: { path: { id: 2 }, query: { revision: 9 } } }));
    await flush();
    expect(screen.queryByTestId('source-remove-dialog')).not.toBeInTheDocument();
  });

  it('brings a removed source back with only its path', async () => {
    get.mockImplementation((path: string) => path === '/sources' ? ok({ items: [source(3, 'Old', { removed_at: 'x' })] }) : ok({}));
    post.mockReturnValue(ok({ ...source(3, 'Old'), restored: true, job_id: 1 }));
    openTab();
    await waitFor(() => expect(screen.getByTestId('source-bring-back')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('source-bring-back'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/sources', { body: { path: 'D:\\Old' } }));
  });

  it('fetches the list again when a source event arrives', async () => {
    await withSource();
    const calls = get.mock.calls.filter((c) => c[0] === '/sources').length;
    act(() => handleEvent({ type: 'source.changed', data: { source_id: 2, change: 'updated' } } as never));
    await waitFor(() => expect(get.mock.calls.filter((c) => c[0] === '/sources').length).toBe(calls + 1));
    expect(useSources.getState().items).not.toBeNull();
  });
});
