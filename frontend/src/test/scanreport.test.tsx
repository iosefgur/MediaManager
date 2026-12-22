import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: async (p: Promise<{ data?: unknown; error?: { code?: string }; response: { ok: boolean; status: number } }>) => {
    const r = await p;
    if (r.response.ok) return r.data;
    const { ApiError } = await import('../api/errors');
    throw new ApiError((r.error?.code ?? 'unknown') as 'unknown', r.response.status, 'x');
  },
}));

import { Admin } from '../components/Admin';
import { StatusBar } from '../components/StatusBar';
import { ScanNotice, noticeText } from '../components/ScanNotice';
import { FilterChips } from '../components/FilterChips';
import { FolderTitle } from '../components/FolderTitle';
import { DEFAULT_FILTER } from '../lib/filter';
import { loadScanSeen, scanSeenKey } from '../platform/scanSeen';
import { useBrowse } from '../state/browse';
import { handleEvent, useLive } from '../state/events';
import { checkScanReport, scanFilter, startCheck, startScanReports, stopScanReports, useScanNotice } from '../state/scanReport';
import { useSession } from '../state/session';
import { useToasts } from '../state/toast';

const KEY = scanSeenKey('http://srv:8775/', 7);
const report = (o: Record<string, unknown> = {}) => ({
  data: { after_scan_id: 4, through_scan_id: 6, photos_added: 12, photos_changed: 3, photos_processing: 0, last_full_scan_at: null, running: null, queued: false, ...o },
  response: { ok: true, status: 200 },
});
const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
const scan = (o: Record<string, unknown> = {}) => ({ id: 7, status: 'running', folder_id: null, files_seen: 12345, files_added: 0, files_changed: 0, files_moved: 0, files_missing: 0, files_failed: 0, started_at: '', finished_at: null, ...o });

beforeEach(() => {
  stopScanReports();
  localStorage.clear();
  get.mockReset();
  post.mockReset();
  useToasts.setState({ toasts: [] });
  useLive.setState({ scan: null, status: null });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse' });
});

describe('scan report', () => {
  it('first start remembers the newest scan and shows nothing', async () => {
    get.mockResolvedValue(report());
    startScanReports(KEY);
    await flush();
    expect(get).toHaveBeenCalledWith('/scans/report', { params: { query: {} } });
    expect(loadScanSeen(KEY)).toBe(6);
    expect(useScanNotice.getState().notice).toBeNull();
  });

  it('asks with the remembered scan and shows the notice with the processing count', async () => {
    localStorage.setItem('mm.scanseen.v1', JSON.stringify({ [KEY]: 4 }));
    get.mockResolvedValue(report({ photos_processing: 5 }));
    startScanReports(KEY);
    await flush();
    expect(get).toHaveBeenCalledWith('/scans/report', { params: { query: { after: 4 } } });
    expect(useScanNotice.getState().notice).toEqual({ after: 4, through: 6, added: 12, changed: 3, processing: 5, bySource: [] });
    useLive.setState({ status: { worker_online: false } as never });
    render(<ScanNotice />);
    expect(screen.getByTestId('scan-notice')).toHaveTextContent('12 new photos, 3 changed');
    expect(screen.getByTestId('scan-processing')).toHaveTextContent('5 still processing');
    expect(loadScanSeen(KEY)).toBe(4);
  });

  it('Show opens the filtered list and remembers the scan; a nothing-found report is remembered silently', async () => {
    localStorage.setItem('mm.scanseen.v1', JSON.stringify({ [KEY]: 4 }));
    get.mockResolvedValue(report());
    startScanReports(KEY);
    await flush();
    render(<ScanNotice />);
    fireEvent.click(screen.getByTestId('scan-show'));
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', found_by_scans: { after: 4, through: 6 } });
    expect(loadScanSeen(KEY)).toBe(6);
    expect(useScanNotice.getState().notice).toBeNull();

    get.mockResolvedValue(report({ after_scan_id: 6, through_scan_id: 8, photos_added: 0, photos_changed: 0 }));
    await act(() => checkScanReport());
    expect(useScanNotice.getState().notice).toBeNull();
    expect(loadScanSeen(KEY)).toBe(8);
  });

  it('an ended scan.changed asks again; a running one does not', async () => {
    localStorage.setItem('mm.scanseen.v1', JSON.stringify({ [KEY]: 4 }));
    get.mockResolvedValue(report({ photos_added: 0, photos_changed: 0, through_scan_id: 4 }));
    startScanReports(KEY);
    await flush();
    get.mockClear();
    handleEvent({ type: 'scan.changed', data: scan() } as never);
    await flush();
    expect(get).not.toHaveBeenCalled();
    handleEvent({ type: 'scan.changed', data: scan({ status: 'completed' }) } as never);
    await flush();
    expect(get).toHaveBeenCalledTimes(1);
  });

  it('the notice grows while unseen and dismissing remembers it', async () => {
    localStorage.setItem('mm.scanseen.v1', JSON.stringify({ [KEY]: 4 }));
    get.mockResolvedValue(report());
    startScanReports(KEY);
    await flush();
    get.mockResolvedValue(report({ through_scan_id: 9, photos_added: 20 }));
    await act(() => checkScanReport());
    expect(get).toHaveBeenLastCalledWith('/scans/report', { params: { query: { after: 4 } } });
    render(<ScanNotice />);
    expect(screen.getByTestId('scan-notice')).toHaveTextContent('20 new photos, 3 changed');
    fireEvent.click(screen.getByTestId('scan-dismiss'));
    expect(loadScanSeen(KEY)).toBe(9);
    expect(screen.queryByTestId('scan-notice')).toBeNull();
  });

  it('a scan already under way found at start shows progress', async () => {
    get.mockResolvedValue(report({ running: scan({ files_seen: 500 }) }));
    startScanReports(KEY);
    await flush();
    expect(useLive.getState().scan?.files_seen).toBe(500);
  });

  it('wording for one photo, none changed', () => {
    expect(noticeText(1, 0)).toBe('1 new photo');
    expect(noticeText(0, 2)).toBe('2 changed');
  });
});

describe('check for new photos', () => {
  it('sends no folder and no allow_mass_missing', async () => {
    post.mockResolvedValue({ data: scan(), response: { ok: true, status: 202 } });
    await startCheck();
    expect(post).toHaveBeenCalledWith('/scans', { body: {} });
  });

  it('409 already_running says a check is under way and fetches its progress', async () => {
    startScanReports(KEY);
    await flush();
    get.mockResolvedValue(report({ running: scan({ files_seen: 12345 }) }));
    post.mockResolvedValue({ error: { code: 'already_running' }, response: { ok: false, status: 409 } });
    await startCheck();
    await flush();
    expect(useToasts.getState().toasts.map((x) => x.text)).toContain('A check is already under way.');
    expect(useLive.getState().scan?.files_seen).toBe(12345);
  });

  it('shows progress to a member and a failed own check says the library cannot be reached', async () => {
    useSession.setState({ user: { id: 7, role: 'member' } as never });
    useLive.setState({ connection: 'live', jobs: { queued: 0, running: 0, failed: 0 }, scan: scan() as never });
    render(<StatusBar />);
    expect(screen.getByTestId('scan-progress')).toHaveTextContent('12,345 files checked');
    startScanReports(KEY);
    post.mockResolvedValue({ data: scan(), response: { ok: true, status: 202 } });
    await startCheck();
    handleEvent({ type: 'scan.changed', data: scan({ status: 'failed', error: 'library_unavailable' }) } as never);
    expect(useToasts.getState().toasts.some((x) => x.text === 'The photo library cannot be reached.')).toBe(true);
  });
});

describe('listing', () => {
  it('the filter chip has a test id', () => {
    useBrowse.setState({ filter: scanFilter(2, 3) });
    render(<FilterChips />);
    expect(screen.getByTestId('filter-chip-scans')).toBeTruthy();
  });

  it('scanFilter and the title', () => {
    expect(scanFilter(2, 3)).toEqual({ versions: 'latest', found_by_scans: { after: 2, through: 3 } });
    useBrowse.setState({ filter: scanFilter(2, 3) });
    render(<FolderTitle count={{ kind: 'total', n: 15 }} />);
    expect(screen.getByTestId('folder-title-text')).toHaveTextContent('New and changed photos');
  });
});

describe('processing refresh', () => {
  it('asks again on a timer and when job counts change, and drops the processing part at 0', async () => {
    vi.useFakeTimers();
    try {
      localStorage.setItem('mm.scanseen.v1', JSON.stringify({ [KEY]: 4 }));
      get.mockResolvedValue(report({ photos_processing: 5 }));
      startScanReports(KEY);
      await act(async () => { await vi.advanceTimersByTimeAsync(0); });
      render(<ScanNotice />);
      expect(screen.getByTestId('scan-processing')).toHaveTextContent('5 still processing');
      expect(screen.getByTestId('scan-processing')).not.toHaveTextContent('AI computer');
      get.mockClear();
      get.mockResolvedValue(report({ photos_processing: 2 }));
      act(() => useLive.setState({ jobs: { queued: 3, running: 1, failed: 0 } }));
      await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
      expect(get).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('scan-processing')).toHaveTextContent('2 still processing');
      get.mockResolvedValue(report({ photos_processing: 0 }));
      await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
      expect(screen.queryByTestId('scan-processing')).toBeNull();
      get.mockClear();
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
      expect(get).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('admin scans list', () => {
  it('shows photo counts and Show uses id - 1 and id', async () => {
    const item = (id: number, a: number | null, c: number | null) => ({ ...scan({ id, status: 'completed' }), photos_added: a, photos_changed: c });
    get.mockResolvedValue({ data: { items: [item(9, 5, 1), item(8, null, null), item(7, 0, 0)], next_cursor: null }, response: { ok: true, status: 200 } });
    const onClose = vi.fn();
    render(<Admin onClose={onClose} />);
    expect(await screen.findByTestId('scan-photos-9')).toHaveTextContent('5 new photos, 1 changed');
    expect(screen.getByTestId('admin-dialog')).toBeTruthy();
    expect(screen.queryByTestId('scan-photos-8')).toBeNull();
    expect(screen.queryByTestId('scan-photos-7')).toBeNull();
    expect(screen.queryByTestId('admin-scan-show-7')).toBeNull();
    fireEvent.click(screen.getByTestId('admin-scan-show-9'));
    expect(useBrowse.getState().filter.found_by_scans).toEqual({ after: 8, through: 9 });
    expect(onClose).toHaveBeenCalled();
  });
});
